  /* The drawing, apart from the controls: they tell it what to show by a "scene" event, and
     an error in here only takes the drawing away (the page then shows the number itself).
     Mountain: Mount Regan and Sawtooth Lake, Idaho, from public elevation data, cut into
     layers as a slicer would and built up as far as the print is. Dials: speed, progress
     and temperatures, set out around the video and never over it. */
  var MOUNTAIN = __MOUNTAIN__;
  var FRAME_MS = 32;
  var canvas = root.getElementById("scene");
  var video = root.getElementById("zoom");
  var g = canvas.getContext && canvas.getContext("2d");
  var still = window.matchMedia("(prefers-reduced-motion: reduce)");
  var FONT = '"Barlow Condensed", "Arial Narrow", sans-serif';
  var W = 0, H = 0, D = 1, last = 0, broken = false;
  var S = { look: "", kind: "none", done: 0, moving: false, pace: 0, mode: "", label: "", percent: null,
            at: null, left: "", layer: "", temps: [] };

  if (!g) { fail(); return; }

  function fail() { broken = true; host.classList.add("flat"); }
  function rgb(c, a) { return "rgba(" + c[0] + "," + c[1] + "," + c[2] + "," + (a === undefined ? 1 : a) + ")"; }
  function mix(a, b, t) {
    return a.map(function (v, i) { return Math.round(v + (b[i] - v) * t); });
  }
  function limit(v, low, high) { return Math.max(low, Math.min(high, v)); }
  function blend(kind, stops) {
    stops.forEach(function (s) { kind.addColorStop(s[0], s[1]); });
    return kind;
  }
  function disc(x, y, rx, ry, fill) {
    g.fillStyle = fill;
    g.beginPath();
    g.ellipse(x, y, rx, ry, 0, 0, 7);
    g.fill();
  }

  /* --- Mountain -------------------------------------------------------------------- */

  var LAYERS = MOUNTAIN.n, TILT = 0.43, BINS = 13, HOT = [255, 90, 79];
  var turn = 0.75, spin = 0, grab = null, walked = 0, sky = null, R = 1, cx = 0, cy = 0, tall = 1;

  /* An outline: its points, the way along it, and which way each side faces. */
  function outline(list) {
    var n = list.length / 2, i, d, q = [];
    var o = { n: n, x: [], y: [], len: [0], p: [] };
    for (i = 0; i <= n; i += 1) {
      o.x.push(list[(i % n) * 2] / 1000);
      o.y.push(list[(i % n) * 2 + 1] / 1000);
      if (i) { o.len.push(o.len[i - 1] + Math.hypot(o.x[i] - o.x[i - 1], o.y[i] - o.y[i - 1])); }
    }
    for (i = 0; i < n; i += 1) {
      d = o.len[i + 1] - o.len[i] || 1;
      q.push([(o.y[i + 1] - o.y[i]) / d, -(o.x[i + 1] - o.x[i]) / d]);
    }
    o.p = q.map(function (v, k) {
      var a = q[(k + n - 1) % n], b = q[(k + 1) % n];
      var x = v[0] * 2 + a[0] + b[0], y = v[1] * 2 + a[1] + b[1], m = Math.hypot(x, y) || 1;
      return [x / m, y / m];
    });
    return o;
  }

  var layers = MOUNTAIN.layers.map(function (layer) { return layer.map(outline); });
  var lake = outline(MOUNTAIN.lake);
  /* The lowest outline is a disc: its sides must face away from the middle. */
  (function () {
    var o = layers[0][0], sum = 0, i;
    for (i = 0; i < o.n; i += 1) { sum += o.p[i][0] * o.x[i] + o.p[i][1] * o.y[i]; }
    if (sum < 0) {
      layers.forEach(function (layer) {
        layer.forEach(function (e) { e.p.forEach(function (v) { v[0] *= -1; v[1] *= -1; }); });
      });
    }
  }());

  var RAMP = [[0, [10, 35, 87]], [0.25, [32, 51, 95]], [0.5, [59, 80, 132]], [0.72, [118, 137, 182]],
              [0.86, [169, 183, 214]], [1, [255, 255, 255]]];
  function ramp(f) {
    var i = 1;
    while (RAMP[i][0] < f && i < RAMP.length - 1) { i += 1; }
    return mix(RAMP[i - 1][1], RAMP[i][1], Math.min(1, (f - RAMP[i - 1][0]) / (RAMP[i][0] - RAMP[i - 1][0])));
  }
  var TOPS = layers.map(function (_, i) { return rgb(ramp(i / (LAYERS - 1))); });
  var WALLS = layers.map(function (_, i) {
    var c = ramp(i / (LAYERS - 1)), out = [], b;
    for (b = 0; b < BINS; b += 1) {
      out.push(rgb(mix(mix(c, [1, 13, 39], 0.72), mix(c, [255, 255, 255], 0.32), b / (BINS - 1))));
    }
    return out;
  });

  function sizeMountain() {
    var small = W < 600, a, i, seed = 7;
    function random() { seed = (seed * 16807) % 2147483647; return seed / 2147483647; }
    R = Math.min(W * (small ? 0.46 : 0.43), H * (small ? 0.36 : 0.5));
    cx = W / 2;
    tall = R * 0.74;
    cy = small ? H * 0.65 : H * 0.665;
    sky = document.createElement("canvas");
    sky.width = canvas.width;
    sky.height = canvas.height;
    a = sky.getContext("2d");
    a.scale(D, D);
    a.fillStyle = blend(a.createLinearGradient(0, 0, 0, H), [[0, "#010d27"], [0.55, "#021742"], [1, "#0a2357"]]);
    a.fillRect(0, 0, W, H);
    for (i = 0; i < 150; i += 1) {
      a.fillStyle = "rgba(255,255,255," + (0.15 + random() * 0.65) + ")";
      a.beginPath();
      a.arc(random() * W, random() * H * 0.62, 0.4 + random() * random() * 1.5, 0, 7);
      a.fill();
    }
    a.fillStyle = blend(a.createRadialGradient(cx, cy, R * 0.2, cx, cy, R * 1.5),
                        [[0, "rgba(169,183,214,.26)"], [1, "rgba(169,183,214,0)"]]);
    a.fillRect(0, 0, W, H);
  }

  function drawMountain(t, dt) {
    var c, s, h = tall / LAYERS, job = S.kind === "job", small = W < 600, i;
    if (!grab) {
      spin *= Math.pow(0.12, dt);
      turn += (0.1 + spin) * dt;
    }
    c = Math.cos(turn);
    s = Math.sin(turn);
    /* The layer being printed; all of them when idle, none when nothing is known. */
    var top = job ? limit(Math.floor(S.done / 100 * LAYERS), 1, LAYERS - 1) : S.kind === "idle" ? LAYERS - 1 : -1;
    function X(x, y) { return cx + (x * c - y * s) * R; }
    function Y(x, y, level) { return cy + (x * s + y * c) * R * TILT - level * h; }
    function loop(o, level) {
      var k;
      g.moveTo(X(o.x[0], o.y[0]), Y(o.x[0], o.y[0], level));
      for (k = 1; k < o.n; k += 1) { g.lineTo(X(o.x[k], o.y[k]), Y(o.x[k], o.y[k], level)); }
      g.closePath();
    }
    function loops(level) {
      g.beginPath();
      layers[level].forEach(function (o) { loop(o, level); });
    }
    /* A layer's sides that face us, by how much light they get. */
    function sides(level) {
      var bins = [], b, m, o, k, x0, y0, x1, y1;
      for (b = 0; b < BINS; b += 1) { bins.push([]); }
      layers[level].forEach(function (e) {
        var nx, ny, j;
        for (j = 0; j < e.n; j += 1) {
          nx = e.p[j][0] * c - e.p[j][1] * s;
          ny = e.p[j][0] * s + e.p[j][1] * c;
          if (ny > 0) {
            bins[limit(Math.round((-nx * 0.78 + ny * 0.42 + 0.25) / 1.1 * (BINS - 1)), 0, BINS - 1)].push(e, j);
          }
        }
      });
      for (b = 0; b < BINS; b += 1) {
        g.fillStyle = WALLS[level][b];
        g.beginPath();
        for (m = 0; m < bins[b].length; m += 2) {
          o = bins[b][m];
          k = bins[b][m + 1];
          x0 = X(o.x[k], o.y[k]) - 0.3;
          y0 = Y(o.x[k], o.y[k], level);
          x1 = X(o.x[k + 1], o.y[k + 1]) + 0.3;
          y1 = Y(o.x[k + 1], o.y[k + 1], level);
          g.moveTo(x0, y0);
          g.lineTo(x1, y1);
          g.lineTo(x1, y1 + h + 0.6);
          g.lineTo(x0, y0 + h + 0.6);
        }
        g.fill();
      }
    }

    g.drawImage(sky, 0, 0, W, H);
    /* The number stands behind the summit. */
    var words = job ? (S.at === null ? "" : S.at + "%") : S.kind === "idle" ? "IDLE" : "";
    var size = Math.min(H * (small ? 0.38 : 0.62), W * (words.length > 3 && job ? 0.4 : 0.52));
    g.textAlign = "center";
    g.textBaseline = "alphabetic";
    g.font = "800 " + size + "px " + FONT;
    g.fillStyle = blend(g.createLinearGradient(0, cy - tall - size * 0.55, 0, cy - tall * 0.1), [[0, "#fff"], [1, "#a9b7d6"]]);
    g.fillText(words, cx, small ? H * 0.47 : H * 0.17 + size * 0.68);
    /* The plate. */
    disc(cx, cy + h * 5, R * 1.13, R * 1.13 * TILT, "rgba(1,13,39,.55)");
    disc(cx, cy + h * 2.6, R * 1.07, R * 1.07 * TILT, "#4a5878");
    disc(cx, cy + h, R * 1.07, R * 1.07 * TILT, "#0a2357");
    g.strokeStyle = "#a9b7d6";
    g.lineWidth = 1;
    g.stroke();
    g.lineJoin = "round";
    for (i = 0; i <= top; i += 1) {
      sides(i);
      g.fillStyle = TOPS[i];
      loops(i);
      g.fill("evenodd");
      g.strokeStyle = i < LAYERS * 0.7 ? "rgba(169,183,214,.3)" : "rgba(255,255,255,.55)";
      g.lineWidth = 0.6;
      g.stroke();
      if (job && i > top - 3) {
        g.strokeStyle = rgb(HOT, (i - top + 3) * 0.17);
        g.lineWidth = 1.4;
        g.stroke();
      }
      if (i === MOUNTAIN.lakeAt) {
        g.fillStyle = blend(g.createLinearGradient(cx - R * 0.5, 0, cx + R * 0.5, 0),
                            [[0, "#3b5084"], [0.5 + 0.3 * Math.sin(t * 0.5), "#e6ecf8"], [1, "#3b5084"]]);
        g.beginPath();
        loop(lake, i);
        g.fill();
      }
    }
    /* Still to print. */
    for (i = top + 1; i < LAYERS && S.kind !== "idle"; i += 1) {
      g.lineWidth = i % 2 ? 0.7 : 1.1;
      g.strokeStyle = "rgba(96,121,178," + (i % 2 ? 0.4 : 0.9) + ")";
      loops(i);
      g.stroke();
    }
    if (job) { nozzle(layers[top][0], top, dt, X, Y); }
  }

  /* The nozzle goes along this layer's outline; what it laid down cools behind it. */
  function nozzle(o, level, dt, X, Y) {
    var total = o.len[o.n], N = 46, tail = total * 0.3, k, a, b, v;
    function at(d) {
      var low = 0, high = o.n, mid, f;
      d = ((d % total) + total) % total;
      while (high - low > 1) {
        mid = (low + high) >> 1;
        if (o.len[mid] <= d) { low = mid; } else { high = mid; }
      }
      f = (d - o.len[low]) / (o.len[low + 1] - o.len[low] || 1);
      return [o.x[low] + (o.x[low + 1] - o.x[low]) * f, o.y[low] + (o.y[low + 1] - o.y[low]) * f];
    }
    if (S.moving) { walked += dt * 0.42 * S.pace; }
    g.lineCap = "round";
    g.globalCompositeOperation = "lighter";
    for (k = N; k > 0 && S.moving; k -= 1) {
      a = at(walked - tail * k / N);
      b = at(walked - tail * (k - 1) / N);
      v = 1 - k / N;
      g.strokeStyle = rgb([255, Math.round(60 + 170 * v * v), Math.round(50 + 140 * v * v * v)], v * 0.95);
      g.lineWidth = 1.5 + v * 3;
      g.beginPath();
      g.moveTo(X(a[0], a[1]), Y(a[0], a[1], level));
      g.lineTo(X(b[0], b[1]), Y(b[0], b[1], level));
      g.stroke();
    }
    a = at(walked);
    var x = X(a[0], a[1]), y = Y(a[0], a[1], level), r = R * (S.moving ? 0.12 + 0.07 * S.pace : 0.08);
    g.fillStyle = blend(g.createRadialGradient(x, y, 0, x, y, r),
                        [[0, "rgba(255,225,210,.95)"], [0.14, "rgba(255,90,79,.6)"], [1, "rgba(238,42,36,0)"]]);
    g.fillRect(x - r, y - r, r * 2, r * 2);
    g.globalCompositeOperation = "source-over";
    var n = Math.max(4, R * 0.021);
    g.fillStyle = blend(g.createLinearGradient(x - n * 2, 0, x + n * 2, 0), [[0, "#4a5878"], [0.35, "#fff"], [1, "#20335f"]]);
    g.beginPath();
    g.moveTo(x - n * 0.3, y - 1);
    g.lineTo(x + n * 0.3, y - 1);
    g.lineTo(x + n * 1.4, y - n * 1.9);
    g.lineTo(x - n * 1.4, y - n * 1.9);
    g.fill();
    g.fillRect(x - n * 1.9, y - n * 3.2, n * 3.8, n * 1.35);
    g.fillRect(x - n * 2.9, y - n * 6.6, n * 5.8, n * 3.2);
    g.fillStyle = "#ee2a24";
    g.fillRect(x - n * 2.9, y - n * 4.2, n * 5.8, n * 0.45);
  }

  /* --- Dials ------------------------------------------------------------------------- */

  var FROM = 2.36, TO = 7.07, needles = {}, MODES = ["silent", "standard", "sport"];
  function angle(f) { return FROM + (TO - FROM) * f; }

  /* A needle on a spring: it runs past its mark a little and settles. */
  function needle(key, wanted, dt) {
    var n = needles[key] || (needles[key] = { v: 0, d: 0 }), i;
    if (still.matches) { n.v = wanted; n.d = 0; return n.v; }
    for (i = 0; i < 4; i += 1) {
      n.d += ((wanted - n.v) * 75 - n.d * 7.5) * dt / 4;
      n.v += n.d * dt / 4;
    }
    n.v = limit(n.v, -0.02, 1.02);
    return n.v;
  }

  function write(words, x, y, size, weight, room) {
    g.font = weight + " " + size + "px " + FONT;
    g.fillText(words, x, y, room);
  }

  function dial(x, y, r, o) {
    var i, a, major, f = o.at;
    g.save();
    g.shadowColor = "rgba(0,0,0,.4)";
    g.shadowBlur = r * 0.1 * D;
    g.shadowOffsetY = r * 0.05 * D;
    disc(x, y, r, r, blend(g.createLinearGradient(x - r, y - r, x + r, y + r),
                          [[0, "#fff"], [0.45, "#a9b7d6"], [0.55, "#4a5878"], [1, "#f2f5fa"]]));
    g.restore();
    disc(x, y, r * 0.945, r * 0.945, "#021742");
    disc(x, y, r * 0.925, r * 0.925, blend(g.createRadialGradient(x, y - r * 0.4, r * 0.1, x, y, r * 0.95),
                                          [[0, "#0a2357"], [1, "#010d27"]]));
    g.lineCap = "butt";
    g.lineWidth = r * 0.055;
    if (o.zone) {
      g.strokeStyle = "#ee2a24";
      g.beginPath();
      g.arc(x, y, r * 0.86, angle(o.zone), TO);
      g.stroke();
    }
    if (o.fill) {
      g.strokeStyle = "#fff";
      g.beginPath();
      g.arc(x, y, r * 0.86, FROM, angle(limit(f, 0.001, 1)));
      g.stroke();
    }
    g.textAlign = "center";
    g.textBaseline = "middle";
    g.strokeStyle = "#fff";
    for (i = 0; i <= o.ticks; i += 1) {
      a = angle(i / o.ticks);
      major = i % o.major === 0;
      g.lineWidth = r * (major ? 0.02 : 0.008);
      g.beginPath();
      g.moveTo(x + Math.cos(a) * r * 0.88, y + Math.sin(a) * r * 0.88);
      g.lineTo(x + Math.cos(a) * r * (major ? 0.76 : 0.81), y + Math.sin(a) * r * (major ? 0.76 : 0.81));
      g.stroke();
      if (major && o.scale) {
        g.fillStyle = "#fff";
        write(String(Math.round(i / o.ticks * o.scale)), x + Math.cos(a) * r * 0.63, y + Math.sin(a) * r * 0.63, r * 0.16, 600);
      }
    }
    if (o.target !== undefined) {
      a = angle(limit(o.target, 0, 1));
      g.strokeStyle = "#ff5a4f";
      g.lineWidth = r * 0.05;
      g.beginPath();
      g.moveTo(x + Math.cos(a) * r * 0.9, y + Math.sin(a) * r * 0.9);
      g.lineTo(x + Math.cos(a) * r * 0.72, y + Math.sin(a) * r * 0.72);
      g.stroke();
    }
    g.fillStyle = "#fff";
    write(o.name, x, y + r * o.nameAt, Math.max(12, r * o.nameSize), 600, r * 1.1);
    write(o.read, x, y + r * o.readAt, r * o.readSize, 800, r * 1.1);
    (o.lines || []).forEach(function (line, k) { write(line, x, y + r * (0.64 + 0.12 * k), Math.max(11, r * 0.12), 600, r * 0.95); });
    g.save();
    g.translate(x, y);
    g.rotate(angle(f));
    g.fillStyle = "#ee2a24";
    g.beginPath();
    g.moveTo(-r * 0.2, -r * 0.026);
    g.lineTo(r * 0.8, -r * 0.007);
    g.lineTo(r * 0.8, r * 0.007);
    g.lineTo(-r * 0.2, r * 0.026);
    g.fill();
    g.restore();
    disc(x, y, r * 0.095, r * 0.095, blend(g.createRadialGradient(x - r * 0.03, y - r * 0.04, 0, x, y, r * 0.1),
                                         [[0, "#fff"], [1, "#a9b7d6"]]));
    g.save();
    g.beginPath();
    g.arc(x, y, r * 0.92, 0, 7);
    g.clip();
    g.globalAlpha = 0.5;
    disc(x, y - r * 0.62, r * 0.72, r * 0.36, blend(g.createLinearGradient(0, y - r, 0, y + r * 0.1),
                                                   [[0, "rgba(169,183,214,.45)"], [1, "rgba(255,255,255,0)"]]));
    g.restore();
  }

  function drawDials(t, dt) {
    var here = canvas.getBoundingClientRect(), box = video.getBoundingClientRect();
    /* Where the video is, with its border. */
    var v = { l: box.left - here.left - 10, r: box.right - here.left + 10, b: box.bottom - here.top + 10 };
    var job = S.kind === "job", stacked = v.l < W * 0.12;
    var r = stacked ? W * 0.235 : Math.min(v.l / 2 - 14, H / 2 - 18);
    var y = stacked ? v.b + r + 12 : H / 2;
    var x1 = stacked ? W * 0.25 : v.l / 2, x2 = stacked ? W * 0.75 : v.r + (W - v.r) / 2;
    var known = MODES.indexOf(S.mode) >= 0, share = 0;
    /* Percent only where the model's modes were measured; else the three modes in turn. */
    if (job && S.moving && known) {
      share = S.percent && S.percent[S.mode] ? S.percent[S.mode] / 150 : [0.2, 0.5, 0.8][MODES.indexOf(S.mode)];
      if (!still.matches) { share += Math.sin(t * 31) * 0.0022 + Math.sin(t * 17.3) * 0.002; }
    }
    dial(x1, y, r, { at: needle("speed", share, dt), ticks: 30, major: 5, zone: 0.8, scale: S.percent ? 150 : 0,
                     name: S.percent ? "SPEED %" : "SPEED", nameAt: -0.27, nameSize: 0.135,
                     read: (S.moving && known ? S.mode : S.label).toUpperCase(), readAt: 0.66, readSize: 0.2 });
    dial(x2, y, r, { at: needle("done", job ? S.done / 100 : 0, dt), ticks: 50, major: 10, fill: true, scale: 100,
                     name: "DONE %", nameAt: -0.27, nameSize: 0.135,
                     read: job && S.at !== null ? S.at + "%" : "–", readAt: 0.45, readSize: 0.32,
                     lines: job ? [S.left ? S.left + " left" : "", S.layer] : [] });
    var n = S.temps.length;
    var small = stacked ? Math.min(W * 0.15, (H - y - r - 18) / 2) : Math.min((H - v.b) / 2 - 8, (v.r - v.l) / (n * 2.2));
    var step = stacked ? W / Math.max(n, 1) : small * 2.2;
    S.temps.forEach(function (one, i) {
      dial((stacked ? W / 2 : (v.l + v.r) / 2) + (i - (n - 1) / 2) * step, H - small - (stacked ? 4 : 10), small,
           { at: needle(one.name, one.actual === null ? 0 : limit(one.actual / one.top, 0, 1), dt), ticks: 10, major: 5,
             target: one.target > 0 ? one.target / one.top : undefined,
             name: one.name.toUpperCase(), nameAt: 0.7, nameSize: 0.17,
             read: one.actual === null ? "–" : Math.round(one.actual) + "°", readAt: 0.36, readSize: 0.4 });
    });
  }

  /* --- one canvas, sharp on any screen, at most about 30 frames a second, and nothing
     while the page is hidden --- */

  function frame(t, dt) {
    /* Basic has no drawing, and the video opened large hides it. */
    if (broken || !W || !S.look || S.look === "basic" || host.classList.contains("big")) { return; }
    try {
      g.setTransform(D, 0, 0, D, 0, 0);
      g.clearRect(0, 0, W, H);
      if (S.look === "dials") { drawDials(t, dt); } else { drawMountain(t, dt); }
    } catch (error) { fail(); }
  }

  function measure() {
    var box = canvas.getBoundingClientRect();
    if (!box.width || !box.height) { return; }
    D = Math.min(2, window.devicePixelRatio || 1);
    W = box.width;
    H = box.height;
    canvas.width = Math.round(W * D);
    canvas.height = Math.round(H * D);
    try { sizeMountain(); } catch (error) { fail(); }
    frame(last / 1000, 0);
  }

  function tick(now) {
    if (broken || still.matches || !host.isConnected) { return; }
    if (!document.hidden && now - last >= FRAME_MS) {
      var dt = Math.min(0.1, (now - last) / 1000);
      last = now;
      frame(now / 1000, dt);
    }
    window.requestAnimationFrame(tick);
  }

  host.addEventListener("scene", function (event) {
    var before = S.look;
    S = event.detail;
    if (S.look !== before) { needles = {}; measure(); }
    if (still.matches) { frame(0, 0); }
  });
  canvas.addEventListener("pointerdown", function (e) {
    if (S.look !== "mountain") { return; }
    grab = [e.clientX, turn];
    spin = 0;
    canvas.setPointerCapture(e.pointerId);
  });
  canvas.addEventListener("pointermove", function (e) {
    if (!grab) { return; }
    var next = grab[1] - (e.clientX - grab[0]) / R * 0.9;
    spin = (next - turn) * 12;
    turn = next;
    if (still.matches) { frame(0, 0); }
  });
  function letGo() { grab = null; }
  canvas.addEventListener("pointerup", letGo);
  canvas.addEventListener("pointercancel", letGo);
  new ResizeObserver(measure).observe(canvas);
  if (document.fonts && document.fonts.load) {
    Promise.all([document.fonts.load("600 20px " + FONT), document.fonts.load("800 20px " + FONT)])
      .then(function () { frame(last / 1000, 0); }, function () {});
  }
  window.requestAnimationFrame(tick);
