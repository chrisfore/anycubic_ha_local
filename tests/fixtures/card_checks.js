/* The checks of the dashboard card, run in the page of card_stub.py. This script is Home
   Assistant: it answers the card's question and takes its actions. Each check writes one line,
   "OK name" or "FAIL name: why", and DONE stands at the end. */
const result = document.getElementById("result");
const place = document.getElementById("place");
const wait = (ms) => new Promise((done) => setTimeout(done, ms));
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

function documents(change) {
  const doc = {
    job: { state: "Printing", job: { file: { display: "part.gcode" } }, progress: { completion: 41.6 },
           anycubic: { name: "My printer", layer: 3, layers: 9, elapsed_minutes: 12, left_minutes: 75 } },
    printer: { temperature: { tool0: { actual: 210, target: 220 }, bed: { actual: 59, target: 60 },
                              chamber: { actual: 33, target: 0 } } },
    status: {
      look: "basic", light: { available: true, on: false },
      speed: { mode: "standard", available: true, percent: { silent: 50, standard: 100, sport: 130 } },
      ace: [{ id: 0, name: "ACE 2 Pro", humidity: 20, temp: 25, auto_feed: true, loaded_slot: 1,
              drying: { active: false, target: null, remaining_minutes: null, set_temp: 45, set_hours: 4 },
              slots: [{ index: 0, material: "PLA", color: "#ff0000", remaining: 50, loaded: true },
                      { index: 1, material: "PETG", color: "#00ff00", remaining: 80, loaded: true }] }],
      more: { numbers: [
        { key: "nozzle_target", label: "Nozzle target", value: 220, min: 0, max: 320, step: 5, unit: "°", available: true },
        { key: "fan_speed", label: "Part fan", value: 40, min: 0, max: 100, step: 1, unit: "%", available: true }],
              bed: { available: false }, again: false, filament: "12.3 g", note: "" } },
    camera: { url: "/api/camera_proxy_stream/camera.p?token=abc", source: "Printer camera" },
    entities: { pause: "button.p_pause", resume: "button.p_resume", stop: "button.p_stop",
                print_again: "button.p_again", bed_clear: "button.p_clear", chamber_light: "light.p",
                speed_mode: "select.p_speed", nozzle_target: "number.p_nozzle", fan_speed: "number.p_fan" },
    boxes: { 0: { drying: "switch.p_drying", auto_feed: "switch.p_feed" } }
  };
  if (change) { change(doc); }
  return doc;
}

function home(change) {
  const h = { asked: [], done: [], states: {}, fail: null, refuse: null, change: change || null };
  Object.values(documents().entities).concat(["switch.p_drying", "switch.p_feed"])
    .forEach((id) => { h.states[id] = { state: "on" }; });
  h.callWS = (message) => {
    h.asked.push(message);
    return h.fail ? Promise.reject(h.fail) : Promise.resolve(documents(h.change));
  };
  h.callService = (domain, action, data, target) => {
    h.done.push([domain + "." + action, target.entity_id, data]);
    return h.refuse ? Promise.reject(h.refuse) : wait(h.slow || 0);
  };
  return h;
}

async function card(h, config) {
  const node = document.createElement("anycubic-printer-card");
  node.setConfig(config || {});
  node.hass = h;
  place.appendChild(node);
  await wait(400);
  const all = (sel) => Array.from(node.shadowRoot.querySelectorAll(sel));
  return {
    node, h,
    $: (id) => node.shadowRoot.getElementById(id),
    all,
    host: () => node.shadowRoot.querySelector("anycubic-view"),
    video: () => {
      const frame = node.shadowRoot.querySelector("#cam iframe");
      const img = frame && frame.contentDocument.querySelector("img");
      return img ? img.getAttribute("src") : null;
    },
    says: () => node.shadowRoot.getElementById("message").textContent,
    named: (label) => all("button").find((b) => b.textContent === label && !b.hidden),
    last: () => h.done[h.done.length - 1],
    number: (label) => all(".more .f").find((f) => f.firstChild.textContent === label),
    async press(button) { button.click(); await wait(150); }
  };
}

async function type(input, value) {
  input.focus();
  input.value = value;
  input.dispatchEvent(new Event("input"));
  input.dispatchEvent(new Event("change"));
  await wait(150);
}

/* Home Assistant puts another element registry in place while it starts: an element defined
   before that is one its dashboards never find. */
await wait(300);
const early = !!customElements.get("anycubic-printer-card");
customElements.define("home-assistant", class extends HTMLElement {});

const checks = {
  async "waits for Home Assistant's own app before it registers"() {
    return !early && !!customElements.get("anycubic-printer-card");
  },
  async "is in the card list"() {
    const one = window.customCards.filter((c) => c.type === "anycubic-printer-card");
    const form = customElements.get("anycubic-printer-card").getConfigForm();
    return one.length === 1 && one[0].name === "Anycubic Printer" && form.schema.length === 2
      && form.schema.every((f) => form.computeLabel(f));
  },
  async "shows the printer, in its own look"() {
    const c = await card(home());
    return c.$("name").textContent === "My printer" && c.$("pill").textContent === "Printing"
      && c.$("left").textContent === "1 h 15 min" && c.$("filament").textContent === "12.3 g"
      && c.$("nozzle").textContent === "210°" && c.host().classList.contains("mountain")
      && c.all(".slot").length === 2 && !c.$("again").offsetParent && document.title === "card"
      && same(c.h.asked[0], { type: "anycubic/card" });
  },
  async "tells an empty slot from a spool nobody has described"() {
    const c = await card(home((d) => {
      Object.assign(d.status.ace[0].slots[0], { material: null, color: null, remaining: null, loaded: false });
      Object.assign(d.status.ace[0].slots[1], { material: null, color: null, remaining: null, loaded: true });
    }));
    return same(c.all(".slot strong").map((name) => name.textContent), ["Empty", "Unknown"])
      && c.all(".slot .sw.none").length === 2;
  },
  async "shows the video and says where it is from"() {
    const c = await card(home());
    return c.video() === "/api/camera_proxy_stream/camera.p?token=abc"
      && !c.$("cam").hidden && c.$("source").textContent.includes("Printer camera");
  },
  async "takes no camera address but Home Assistant's own"() {
    /* One that would load: a foreign address that fails is taken out anyway. */
    const pixel = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";
    const c = await card(home((d) => { d.camera.url = pixel; }));
    return c.$("cam").hidden && !c.$("cam").firstChild;
  },
  async "asks for the printer it is set to"() {
    const c = await card(home(), { device: "abc" });
    return same(c.h.asked[0], { type: "anycubic/card", device_id: "abc" });
  },
  async "pauses and resumes"() {
    const c = await card(home());
    await c.press(c.$("pause"));
    const paused = same(c.last(), ["button.press", "button.p_pause", {}]);
    c.h.change = (d) => { d.job.state = "Paused"; };
    await wait(3200);
    await c.press(c.$("pause"));
    return paused && same(c.last(), ["button.press", "button.p_resume", {}]);
  },
  async "asks before it stops a print"() {
    const c = await card(home());
    await c.press(c.$("stop"));
    const asked = c.h.done.length === 0 && !c.$("confirm").hidden;
    await wait(600);
    await c.press(c.$("stop-yes"));
    return asked && c.h.done.length === 1 && same(c.last(), ["button.press", "button.p_stop", {}]);
  },
  async "asks before it prints again, and shows it only when idle"() {
    const c = await card(home((d) => { d.job.state = "Operational"; d.status.more.again = true; }));
    const shown = !c.$("again").hidden && c.$("pause").hidden;
    await c.press(c.$("again"));
    const asked = c.h.done.length === 0 && c.$("sure-text").textContent === "Print the last file again?";
    await c.press(c.$("sure-no"));
    const kept = c.h.done.length === 0 && c.$("sure").hidden;
    await c.press(c.$("again"));
    await wait(600);
    await c.press(c.$("sure-yes"));
    return shown && asked && kept && same(c.last(), ["button.press", "button.p_again", {}]);
  },
  async "asks before it calls the bed clear"() {
    const c = await card(home((d) => { d.status.more.bed.available = true; }));
    await c.press(c.named("Bed is clear"));
    const asked = c.h.done.length === 0 && c.$("sure-text").textContent === "Is the bed empty?";
    await wait(600);
    await c.press(c.$("sure-yes"));
    return asked && same(c.last(), ["button.press", "button.p_clear", {}]);
  },
  async "takes no answer from the second press of a double click"() {
    const c = await card(home());
    c.$("stop").click();
    c.$("stop-yes").click();
    await wait(150);
    const kept = c.h.done.length === 0 && !c.$("confirm").hidden;
    c.h.change = (d) => { d.job.state = "Operational"; d.status.more.again = true; };
    await wait(3200);
    c.$("again").click();
    c.$("sure-yes").click();
    await wait(150);
    return kept && c.h.done.length === 0 && !c.$("sure").hidden;
  },
  async "asks right at the button, in every look"() {
    const wrong = [];
    for (const look of ["mountain", "dials", "basic"]) {
      const c = await card(home((d) => {
        d.job.state = "Operational"; d.status.more.again = true; d.status.more.bed.available = true;
      }), { look });
      for (const button of [c.named("Bed is clear"), c.$("again"), c.all(".help")[0]]) {
        button.scrollIntoView({ block: "center" });
        await c.press(button);
        const box = c.all(".askbox").find((b) => !b.hidden);
        const a = button.getBoundingClientRect(), b = box.getBoundingClientRect();
        const gap = Math.max(b.top - a.bottom, a.top - b.bottom, b.left - a.right, a.left - b.right);
        const v = c.$("zoom").getBoundingClientRect();
        const covers = !(b.right <= v.left || b.left >= v.right || b.bottom <= v.top || b.top >= v.bottom);
        const at = c.node.shadowRoot.elementFromPoint(b.left + b.width / 2, b.top + 8);
        if (gap < 0 || gap > 12 || covers || b.top < 0 || b.bottom > window.innerHeight || !box.contains(at)
            || c.host().scrollHeight > c.host().clientHeight + 1) {
          wrong.push(look + " " + button.textContent + " gap " + Math.round(gap) + (covers ? " on the video" : ""));
        }
        c.host().dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
        if (!box.hidden) { wrong.push(look + " stays open"); }
      }
      c.node.remove();
    }
    if (wrong.length) { throw new Error(wrong.join("; ")); }
    return true;
  },
  async "has one question open at a time, and closes it when its button goes"() {
    const c = await card(home((d) => {
      d.job.state = "Operational"; d.status.more.again = true; d.status.more.bed.available = true;
    }));
    await c.press(c.named("Bed is clear"));
    await c.press(c.all(".help")[0]);
    const one = c.$("sure").hidden && !c.$("help").hidden;
    /* A press anywhere else closes it, one inside does not. */
    await c.press(c.$("help-text"));
    const kept = !c.$("help").hidden;
    await c.press(c.$("name"));
    const closed = c.$("help").hidden;
    await c.press(c.$("again"));
    c.h.change = null;
    await wait(3200);
    return one && kept && closed && c.$("sure").hidden && c.h.done.length === 0;
  },
  async "explains Auto Feed, beside its name and its switch"() {
    const c = await card(home(), { look: "basic" });
    const row = c.all(".ctlrow").find((r) => r.textContent.includes("Auto Feed"));
    const [name, help, feed] = Array.from(row.children);
    const near = feed.getBoundingClientRect().left - name.getBoundingClientRect().right < 60;
    await c.press(help);
    const says = !c.$("help").hidden && /same material and color/.test(c.$("help-text").textContent);
    await c.press(help);
    return near && says && c.$("help").hidden && help.getAttribute("aria-label") === "What Auto Feed does"
      && c.h.done.length === 0;
  },
  async "says nothing under Idle or under the speeds it cannot change"() {
    const c = await card(home((d) => { d.job.state = "Operational"; d.status.speed.available = false; }));
    return c.$("pill").textContent === "Idle" && c.$("file").textContent === "" && c.$("speed-note").textContent === ""
      && c.$("speed-sport").disabled;
  },
  async "is dark or light in Dials as the dashboard is"() {
    const h = home();
    h.themes = { darkMode: true };
    const c = await card(h, { look: "dials" });
    const ink = () => getComputedStyle(c.$("name")).color;
    const dark = ink();
    c.node.hass = Object.assign({}, h, { themes: { darkMode: false } });
    await wait(50);
    return dark === "rgb(255, 255, 255)" && ink() === "rgb(2, 23, 66)";
  },
  async "has no bed button for a user who may not press it"() {
    const c = await card(home((d) => { d.status.more.bed = null; }));
    return !c.named("Bed is clear") && !!c.number("Part fan");
  },
  async "sets the speed, the light and the auto-feed"() {
    const c = await card(home());
    await c.press(c.$("speed-sport"));
    const speed = same(c.last(), ["select.select_option", "select.p_speed", { option: "sport" }]);
    await c.press(c.$("light"));
    const light = same(c.last(), ["light.turn_on", "light.p", {}]);
    await c.press(c.all("button.switch")[0]);
    return speed && light && same(c.last(), ["switch.turn_off", "switch.p_feed", {}]);
  },
  async "starts the dryer"() {
    const c = await card(home());
    await type(c.all(".typed input")[0], "1:30");
    await c.press(c.named("Start drying"));
    return same(c.last(), ["anycubic.start_drying", "switch.p_drying", { temperature: 45, minutes: 90 }]);
  },
  async "adds time to the dryer and stops it"() {
    const c = await card(home((d) => { Object.assign(d.status.ace[0].drying, { active: true, remaining_minutes: 50, target: 45 }); }));
    await c.press(c.named("+30 min"));
    const added = same(c.last(), ["anycubic.add_drying_time", "switch.p_drying", { minutes: 30 }]);
    await c.press(c.named("Stop drying"));
    return added && same(c.last(), ["switch.turn_off", "switch.p_drying", {}]);
  },
  async "sends a typed number at once"() {
    const c = await card(home());
    await type(c.number("Nozzle target").querySelector("input"), "235");
    return c.h.done.length === 1 && same(c.last(), ["number.set_value", "number.p_nozzle", { value: 235 }]);
  },
  async "sends several steps as one"() {
    const c = await card(home());
    const plus = c.number("Part fan").querySelectorAll("button")[1];
    plus.click(); plus.click(); plus.click();
    await wait(200);
    const waited = c.h.done.length === 0 && c.number("Part fan").querySelector("input").value === "70%";
    await wait(1000);
    return waited && c.h.done.length === 1 && same(c.last(), ["number.set_value", "number.p_fan", { value: 70 }]);
  },
  async "sends a correction, whatever the last status said"() {
    const c = await card(home());
    c.h.slow = 1500;
    const input = c.number("Nozzle target").querySelector("input");
    await type(input, "300");
    await type(input, "220");
    await wait(300);
    return same(c.h.done.map((d) => d[2].value), [300, 220]);
  },
  async "shows the printer's number again after one is typed and put back"() {
    const c = await card(home());
    const input = c.number("Nozzle target").querySelector("input");
    input.focus();
    input.value = "2";
    input.dispatchEvent(new Event("input"));
    input.value = "220°";
    input.dispatchEvent(new Event("input"));
    input.dispatchEvent(new Event("blur"));
    c.h.change = (d) => { d.status.more.numbers[0].value = 0; };
    await wait(3200);
    return input.value === "0°" && c.h.done.length === 0;
  },
  async "refuses a number out of range itself"() {
    const c = await card(home());
    await type(c.number("Nozzle target").querySelector("input"), "400");
    return c.h.done.length === 0 && c.says() === "Nozzle target: type a number from 0 to 320.";
  },
  async "says what Home Assistant refused, in its words"() {
    const c = await card(home());
    c.h.refuse = { code: "home_assistant_error", message: "The dryer is already running." };
    await c.press(c.named("Start drying"));
    const own = c.says() === "The dryer is already running.";
    c.h.refuse = { code: "unauthorized", message: "Unauthorized" };
    await c.press(c.$("light"));
    return own && c.says() === "Your Home Assistant user may not do this.";
  },
  async "says so when an entity is unavailable, and calls nothing"() {
    const c = await card(home());
    c.h.states["button.p_pause"].state = "unavailable";
    await c.press(c.$("pause"));
    return c.h.done.length === 0 && c.says() === "This control is not available right now.";
  },
  async "hides the light of a printer whose light is turned off in Home Assistant"() {
    const c = await card(home((d) => { delete d.entities.chamber_light; }));
    return c.$("light").hidden;
  },
  async "says when the printer is not connected, and comes back"() {
    const h = home();
    h.fail = { code: "not_loaded", message: "The printer is not connected." };
    const c = await card(h);
    const said = c.says() === "The printer is not connected." && c.$("cam").hidden;
    h.fail = 3;
    await wait(3100);
    const lost = c.says() === "Home Assistant did not answer. Trying again.";
    h.fail = null;
    await wait(3100);
    return said && lost && c.says() === "" && c.$("pill").textContent === "Printing" && !c.$("cam").hidden;
  },
  async "an offline printer keeps no old temperature"() {
    const c = await card(home());
    c.h.change = (d) => { d.job.state = "Offline"; d.printer = null; };
    await wait(3200);
    return c.$("nozzle").textContent === "–" && c.$("pill").textContent === "Offline";
  },
  async "has one video, also when its address changes or the card is moved"() {
    /* The page itself asks again after minutes; an ended stream asks at once after 10 s. */
    const c = await card(home());
    const first = c.$("cam").firstChild;
    const box = document.createElement("div");
    place.appendChild(box);
    box.appendChild(c.node);
    await wait(300);
    const moved = c.video() === "/api/camera_proxy_stream/camera.p?token=abc" && c.$("cam").childElementCount === 1;
    await wait(10500);
    c.h.change = (d) => { d.camera.url = "/api/camera_proxy_stream/camera.p?token=new"; };
    await wait(3200);
    c.$("cam").firstChild.contentDocument.querySelector("img").dispatchEvent(new Event("error"));
    await wait(300);
    return moved && !first.isConnected && c.$("cam").childElementCount === 1
      && c.video() === "/api/camera_proxy_stream/camera.p?token=new";
  },
  async "gives a press without an answer back, and says so"() {
    const c = await card(home());
    c.h.callService = () => new Promise(() => {});
    c.$("speed-sport").click();
    const at = c.$("speed-note").textContent === "Waiting for the printer" && c.$("stop").disabled;
    await wait(25500);
    return at && c.says().includes("did not answer in time") && !c.$("stop").disabled
      && !c.$("speed-sport").disabled && c.$("speed-note").textContent === "";
  },
  async "waits longer for Print again, which the printer may take a minute to answer"() {
    const c = await card(home((d) => { d.job.state = "Operational"; d.status.more.again = true; }));
    c.h.callService = () => wait(60000).then(() => Promise.reject({ code: "x", message: "Not confirmed." }));
    await c.press(c.$("again"));
    await wait(600);
    await c.press(c.$("sure-yes"));
    await wait(30000);
    const quiet = c.says() === "" && c.$("again").disabled;
    await wait(30500);
    return quiet && c.says() === "Not confirmed." && !c.$("again").disabled;
  },
  async "does not mix up two speed changes, one right after the other"() {
    const c = await card(home());
    c.h.change = (d) => { d.status.speed.mode = "sport"; };
    await c.press(c.$("speed-sport"));
    await wait(300);
    const first = c.$("speed-sport").getAttribute("aria-pressed") === "true";
    c.h.slow = 14000;
    await c.press(c.$("speed-silent"));
    await wait(12000);
    const during = c.says() === "" && c.$("speed-note").textContent === "Waiting for the printer";
    c.h.change = (d) => { d.status.speed.mode = "silent"; };
    await wait(5000);
    return first && during && c.says() === "" && c.$("speed-silent").getAttribute("aria-pressed") === "true"
      && c.$("speed-note").textContent === "";
  },
  async "asks again after a question without an answer"() {
    const c = await card(home());
    const ws = c.h.callWS;
    c.h.callWS = () => new Promise(() => {});
    await wait(18500);
    const said = c.says().includes("did not answer");
    c.h.callWS = ws;
    await wait(18500);
    return said && c.$("pill").textContent === "Printing" && c.says() === "";
  },
  async "keeps the look on this device, for this printer"() {
    localStorage.clear();
    const c = await card(home());
    await c.press(c.$("look-dials"));
    const now = c.host().classList.contains("dials") && c.h.done.length === 0;
    const again = await card(home());
    const other = await card(home(), { device: "abc" });
    const set = await card(home(), { look: "basic" });
    localStorage.clear();
    return now && again.host().classList.contains("dials") && other.host().classList.contains("mountain")
      && set.host().classList.contains("basic");
  },
  async "opens the video large above everything, and closes it"() {
    const c = await card(home());
    await c.press(c.$("zoom"));
    const box = c.$("zoom").getBoundingClientRect();
    const open = c.$("viewer").matches(":popover-open") && c.$("zoom").matches(":popover-open")
      && Math.abs(box.width - document.documentElement.clientWidth) < 20 && box.top === 0 && box.height > innerHeight * .7;
    const on = c.node.shadowRoot.elementFromPoint(innerWidth / 2, innerHeight / 2);
    const top = on === c.$("cam") || on === c.$("zoom");
    await c.press(c.$("viewer-close"));
    return open && top && c.$("viewer").hidden && !c.$("zoom").hasAttribute("popover")
      && c.$("zoom").getBoundingClientRect().width < innerWidth;
  },
  async "ends the stream and the questions when it is taken away, and starts again"() {
    const c = await card(home());
    const cam = c.$("cam");
    c.node.remove();
    await wait(50);
    const asked = c.h.asked.length;
    await wait(6500);
    const quiet = c.h.asked.length === asked && !cam.firstChild;
    place.appendChild(c.node);
    await wait(400);
    return quiet && c.h.asked.length > asked && c.$("name").textContent === "My printer";
  },
  async "leaves nothing of the old view behind when it is put back"() {
    const c = await card(home());
    const root = c.node.shadowRoot;
    let kept = 0;
    const add = root.addEventListener;
    root.addEventListener = function () { kept += 1; return add.apply(this, arguments); };
    for (let round = 0; round < 3; round += 1) {
      c.node.remove();
      await wait(20);
      place.appendChild(c.node);
      await wait(50);
    }
    await wait(300);
    /* Escape closes the large video all the same. */
    await c.press(c.$("zoom"));
    const open = !c.$("viewer").hidden;
    c.$("zoom").dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    return kept === 0 && open && c.$("viewer").hidden;
  },
  async "stays as it is when the dashboard moves it"() {
    const c = await card(home());
    const before = c.host();
    c.node.remove();
    place.appendChild(c.node);
    await wait(100);
    return c.host() === before && c.h.asked.length === 1;
  },
  async "goes to another printer when it is set to one"() {
    const c = await card(home());
    c.node.setConfig({ device: "abc" });
    await wait(300);
    return same(c.h.asked[c.h.asked.length - 1], { type: "anycubic/card", device_id: "abc" })
      && c.$("name").textContent === "My printer";
  },
  async "refuses settings it does not know"() {
    const node = document.createElement("anycubic-printer-card");
    let refused = 0;
    [{ look: "pink" }, { look: "constructor" }, { device: 3 }].forEach((config) => {
      try { node.setConfig(config); } catch (error) { refused += 1; }
    });
    node.setConfig({ look: "" });
    node.setConfig({ look: null, device: null });
    return refused === 3;
  },
  async "keeps its styles to itself"() {
    const plain = document.createElement("button");
    document.body.appendChild(plain);
    await card(home());
    const style = getComputedStyle(plain);
    const out = style.height !== "50px" && getComputedStyle(document.documentElement).getPropertyValue("--navy") === "";
    plain.remove();
    return out;
  },
  async "has its font for the drawing"() {
    await card(home());
    return document.fonts.check('800 20px "Barlow Condensed"')
      && Array.from(document.fonts).filter((f) => f.family.includes("Barlow")).length === 2;
  }
};

await customElements.whenDefined("anycubic-printer-card");
for (const name of Object.keys(checks)) {
  let line;
  try {
    line = (await checks[name]()) === true ? "OK " + name : "FAIL " + name;
  } catch (error) {
    line = "FAIL " + name + ": " + error;
  }
  result.textContent += line + "\n";
  place.replaceChildren();
}
result.textContent += "DONE\n";
