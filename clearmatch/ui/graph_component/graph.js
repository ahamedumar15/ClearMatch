/* ClearMatch graph canvas: a Streamlit component (v1 protocol) around a locally bundled Cytoscape.js.
 *
 * Python sends the current bounded graph on every refresh. This script keeps one Cytoscape instance for the life
 * of the iframe and applies only the difference: new nodes are placed beside a neighbour that is already drawn and
 * fade in in the order the run produced them, removed ones go, changed ones update in place. The selection is never
 * reset by a refresh, and once the officer pans or zooms, neither is the viewport; until then the view follows the
 * growing graph. "Reset layout" and "Fit" do the rest on request.
 *
 * Look: each entity type has a gradient fill and a soft halo in its colour, and each relationship is a gently
 * curved line that blends from its source's colour into its target's. How a relationship is known is shown by the
 * line pattern (solid, dashed, dotted) and a mark on its label, never by colour alone.
 *
 * Everything shown is text set through Cytoscape's canvas renderer (never innerHTML), from JSON the server built.
 */
(function () {
  "use strict";

  // [light stop, deep stop, glow] per entity type.
  var PALETTE = {
    DESIGNATED_PERSON: ["#ff8a8a", "#c81e1e", "#ff4d4d"],
    SANCTIONS_DESIGNATION: ["#f58b8b", "#7f1d1d", "#e04848"],
    CUSTOMER: ["#93cdff", "#2563eb", "#4f8dff"],
    PERSON: ["#d5dde8", "#56657a", "#94a3b8"],
    ORGANIZATION: ["#d6c8ff", "#6d28d9", "#9b6bff"],
    ACCOUNT: ["#7ef0dc", "#0f766e", "#2dd4bf"],
    TRANSACTION: ["#ffe08a", "#d97706", "#fbbf24"],
    ADDRESS: ["#ffc79a", "#9a3412", "#fb923c"],
    EVIDENCE: ["#eef0f3", "#6b7280", "#a3a8b3"]
  };
  var SHAPES = {
    DESIGNATED_PERSON: "round-diamond", SANCTIONS_DESIGNATION: "round-tag", CUSTOMER: "ellipse", PERSON: "ellipse",
    ORGANIZATION: "round-rectangle", ACCOUNT: "round-rectangle", TRANSACTION: "round-hexagon", ADDRESS: "ellipse",
    EVIDENCE: "round-rectangle"
  };
  var SIZE = {
    DESIGNATED_PERSON: [56, 56], SANCTIONS_DESIGNATION: [40, 32], CUSTOMER: [34, 34], PERSON: [30, 30],
    ORGANIZATION: [40, 32], ACCOUNT: [36, 28], TRANSACTION: [34, 30], ADDRESS: [28, 28], EVIDENCE: [22, 20]
  };
  // Line icons drawn for ClearMatch (24-unit grid, 2-unit stroke), one per entity type: [glyph, ink, size].
  var ICONS = {
    DESIGNATED_PERSON: ['<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="3"/>' +
      '<path d="M12 1.5v4M12 18.5v4M1.5 12h4M18.5 12h4"/>', "#ffffff", "46%"],
    SANCTIONS_DESIGNATION: ['<path d="M12 2.5l8 3v6c0 5-3.4 8.6-8 10-4.6-1.4-8-5-8-10v-6z"/>' +
      '<path d="M12 8v5M12 16.2v.1"/>', "#ffffff", "58%"],
    CUSTOMER: ['<circle cx="12" cy="8" r="4"/><path d="M4.5 20.5c.8-4 3.8-6.5 7.5-6.5s6.7 2.5 7.5 6.5"/>',
      "#ffffff", "56%"],
    PERSON: ['<circle cx="12" cy="8" r="3.6"/><path d="M5 20.5c.7-3.7 3.5-6 7-6s6.3 2.3 7 6"/>' +
      '<path d="M16.5 4.5l2-1M7.5 4.5l-2-1"/>', "#1e293b", "56%"],
    ORGANIZATION: ['<path d="M4 21V5.5L12 3l8 2.5V21"/><path d="M2.5 21h19M9 21v-4h6v4"/>' +
      '<path d="M8.5 8.5h1M14.5 8.5h1M8.5 12.5h1M14.5 12.5h1"/>', "#ffffff", "58%"],
    ACCOUNT: ['<rect x="3" y="5.5" width="18" height="13" rx="2.5"/><path d="M3 10h18M7 14.5h3"/>',
      "#ffffff", "62%"],
    TRANSACTION: ['<path d="M4 8h14.5M15 4.5L18.5 8 15 11.5"/><path d="M20 16H5.5M9 12.5L5.5 16 9 19.5"/>',
      "#3b2300", "58%"],
    ADDRESS: ['<path d="M12 21.5s-6.5-6-6.5-11.5a6.5 6.5 0 0113 0c0 5.5-6.5 11.5-6.5 11.5z"/>' +
      '<circle cx="12" cy="10" r="2.4"/>', "#ffffff", "58%"],
    EVIDENCE: ['<path d="M6.5 2.5h7.5l4.5 4.5v14.5h-12z"/><path d="M14 2.5V7h4.5M9.5 12h5M9.5 15.5h5"/>',
      "#1f2937", "62%"]
  };
  var TYPE_LABEL = {
    DESIGNATED_PERSON: "Designated person", SANCTIONS_DESIGNATION: "Designation", CUSTOMER: "Customer",
    PERSON: "Person in records", ORGANIZATION: "Organisation", ACCOUNT: "Account", TRANSACTION: "Transaction",
    ADDRESS: "Address", EVIDENCE: "Evidence"
  };

  function iconSvg(type, ink, px) {
    return '<svg xmlns="http://www.w3.org/2000/svg" width="' + (px || 24) + '" height="' + (px || 24) +
      '" viewBox="0 0 24 24" fill="none" stroke="' + (ink || ICONS[type][1]) + '" stroke-width="2" ' +
      'stroke-linecap="round" stroke-linejoin="round">' + ICONS[type][0] + "</svg>";
  }
  function iconUri(type) { return "data:image/svg+xml;utf8," + encodeURIComponent(iconSvg(type, null, 48)); }
  var STATUS_CLASS = {
    "finding:OPEN": "f-open", "finding:INFO_REQUESTED": "f-open", "finding:CONFIRMED": "f-confirmed",
    "finding:ESCALATED": "f-confirmed", "finding:DISMISSED": "f-dismissed",
    "alert:CLEARED": "a-cleared", "alert:CLEARED_BY_OFFICER": "a-cleared", "alert:FREEZE_REJECTED": "a-cleared",
    "alert:PENDING_APPROVAL": "a-freeze", "alert:AWAITING_SUBMISSION": "a-freeze", "alert:FREEZE_APPROVED": "a-freeze",
    "alert:ESCALATED": "a-review", "alert:INFO_REQUESTED": "a-review", "alert:OPEN": "a-review", "alert:IN_REVIEW": "a-review"
  };
  var STATUS_CLASSES = "f-open f-confirmed f-dismissed a-cleared a-freeze a-review";
  var ID_RE = /^[A-Za-z0-9|._-]{1,200}$/;
  var FONT = "Inter, 'Segoe UI', system-ui, sans-serif";
  var MAX_FIT_ZOOM = 1.25;

  var cy = null;
  var dark = true;
  var fg = "#e8ecf4";
  var muted = "#9aa5b8";
  var pill = "rgba(10,14,24,0.78)";
  var themeKey = "";
  var lastLayoutToken = null;
  var lastFocusToken = null;
  var lastHighlight = "";
  var focusMode = false;
  var animate = true;
  var statusLabels = {};
  var lastParsed = { nodes: [], edges: [], truncated: false };
  var userMoved = false;
  var programmatic = 0;
  var flowTimer = null;
  var reduceMotion = !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);

  function post(type, extra) {
    var msg = { isStreamlitMessage: true, type: type };
    for (var k in extra) { if (Object.prototype.hasOwnProperty.call(extra, k)) { msg[k] = extra[k]; } }
    window.parent.postMessage(msg, "*");
  }
  function setValue(value) { post("streamlit:setComponentValue", { value: value, dataType: "json" }); }
  function setHeight() { post("streamlit:setFrameHeight", { height: document.getElementById("wrap").offsetHeight + 2 }); }
  function motion() { return animate && !reduceMotion; }
  function hash(s) { var h = 0; for (var i = 0; i < s.length; i++) { h = (h * 31 + s.charCodeAt(i)) | 0; } return Math.abs(h); }

  // ---------------------------------------------------------------- style
  // Later rules win, so the order is: base, per type, states, then emphasis.

  function style() {
    var types = Object.keys(PALETTE);
    var nodeBase = [{ selector: "node", style: {
      "label": "data(label)", "font-family": FONT, "font-size": 11, "font-weight": 600, "color": fg,
      "text-valign": "bottom", "text-halign": "center", "text-margin-y": 7, "text-wrap": "wrap",
      "text-max-width": 140, "line-height": 1.25, "min-zoomed-font-size": 4, "text-background-color": pill,
      "text-background-opacity": 1, "text-background-shape": "round-rectangle", "text-background-padding": 3,
      "background-fill": "radial-gradient", "background-gradient-stop-positions": "0 100", "border-width": 1,
      "border-color": dark ? "rgba(255,255,255,0.35)" : "rgba(15,23,42,0.25)", "underlay-padding": 7,
      "underlay-opacity": dark ? 0.22 : 0.14, "underlay-shape": "ellipse", "overlay-opacity": 0 } }];
    var nodeTypes = types.map(function (t) {
      var p = PALETTE[t];
      return { selector: "node[type = '" + t + "']", style: {
        "background-gradient-stop-colors": p[0] + " " + p[1], "shape": SHAPES[t], "underlay-color": p[2],
        "width": SIZE[t][0], "height": SIZE[t][1], "background-image": iconUri(t),
        "background-width": ICONS[t][2], "background-height": ICONS[t][2], "background-image-opacity": 0.96,
        "background-image-containment": "over", "background-clip": "none" } };
    });
    var nodeStates = [
      { selector: "node[type = 'DESIGNATED_PERSON']", style: { "font-size": 12, "font-weight": 700,
        "underlay-padding": 14, "underlay-opacity": dark ? 0.34 : 0.2, "text-margin-y": 9 } },
      { selector: "node[type = 'EVIDENCE']", style: { "font-size": 8.5, "font-weight": 500, "color": muted } },
      { selector: "node.a-review", style: { "outline-width": 2, "outline-color": "#f59e0b", "outline-offset": 3,
        "outline-style": "dotted", "outline-opacity": 0.85 } },
      { selector: "node.f-open", style: { "outline-width": 2.5, "outline-color": "#fbbf24", "outline-offset": 3,
        "outline-style": "dashed", "outline-opacity": 0.95 } },
      { selector: "node.f-confirmed, node.a-freeze", style: { "outline-width": 3, "outline-color": "#ff5c5c",
        "outline-offset": 3, "outline-style": "solid", "outline-opacity": 1 } },
      { selector: "node.f-dismissed, node.a-cleared", style: { "opacity": 0.5, "underlay-opacity": 0 } },
      { selector: "node:selected", style: { "underlay-opacity": 0.55, "underlay-padding": 12, "border-width": 2.5,
        "border-color": dark ? "#ffffff" : "#0f172a" } }
    ];
    var edgeBase = [{ selector: "edge", style: {
      "width": 2, "curve-style": "unbundled-bezier", "control-point-distances": "data(bend)",
      "control-point-weights": 0.5, "line-fill": "linear-gradient", "line-gradient-stop-positions": "0 100",
      "line-opacity": 0.85, "target-arrow-shape": "triangle-backcurve", "arrow-scale": 0.8, "label": "data(label)",
      "font-family": FONT, "font-size": 8, "color": muted, "text-rotation": "autorotate", "min-zoomed-font-size": 6,
      "text-background-color": pill, "text-background-opacity": 1, "text-background-shape": "round-rectangle",
      "text-background-padding": 2, "overlay-opacity": 0 } }];
    // The colour weave: every relationship blends from its source's colour into its target's.
    var weave = [];
    types.forEach(function (a) {
      types.forEach(function (b) {
        weave.push({ selector: "edge[st = '" + a + "'][tt = '" + b + "']", style: {
          "line-gradient-stop-colors": PALETTE[a][2] + " " + PALETTE[b][2], "target-arrow-color": PALETTE[b][2] } });
      });
    });
    var edgeStates = [
      { selector: "edge[basis = 'inferred']", style: { "line-style": "dashed", "line-dash-pattern": [7, 5] } },
      { selector: "edge[basis = 'unverified']", style: { "line-style": "dotted", "width": 2.4,
        "line-dash-pattern": [1.5, 4.5] } },
      { selector: "edge[basis = 'disputed']", style: { "line-style": "dashed", "line-fill": "solid",
        "line-color": "#ff5c5c", "target-arrow-color": "#ff5c5c", "color": "#ff9b9b" } },
      { selector: "edge[?screening]", style: { "width": 1.6, "line-opacity": 0.7, "arrow-scale": 0.65 } },
      { selector: "edge[review = 'confirmed']", style: { "width": 3.6, "line-opacity": 1 } },
      { selector: "edge[review = 'cleared'], edge[review = 'dismissed']", style: { "line-opacity": 0.22,
        "text-opacity": 0.4 } },
      { selector: "edge[rel = 'SUPPORTED_BY']", style: { "line-style": "dotted", "width": 1, "line-fill": "solid",
        "line-color": "#9ca3af", "line-opacity": 0.5, "target-arrow-shape": "none", "font-size": 7 } },
      { selector: "edge:selected", style: { "width": 4, "line-opacity": 1, "color": fg, "font-size": 9.5 } }
    ];
    var emphasis = [
      { selector: ".hidden, .unfocused", style: { "display": "none" } },
      { selector: ".faded", style: { "opacity": 0.1 } },
      { selector: "node.hl", style: { "opacity": 1, "underlay-opacity": 0.6, "underlay-padding": 13,
        "border-width": 2.5, "border-color": "#ffe08a" } },
      { selector: "edge.hl", style: { "opacity": 1, "width": 4.5, "line-opacity": 1, "line-style": "dashed",
        "line-dash-pattern": [10, 6], "color": fg, "font-size": 10, "text-opacity": 1 } },
      { selector: ".entering", style: { "opacity": 0 } }
    ];
    return [].concat(nodeBase, nodeTypes, nodeStates, edgeBase, weave, edgeStates, emphasis);
  }

  // ---------------------------------------------------------------- data

  function nodeData(n) {
    var status = statusLabels[n.status] || "";
    return { id: n.id, label: n.label + (status ? "\n" + status : ""), type: n.type, seq: n.seq, status: n.status };
  }
  function edgeData(e, types) {
    var h = hash(e.id);
    var bend = (h % 2 ? 1 : -1) * (12 + (h % 17));
    return { id: e.id, source: e.source, target: e.target, rel: e.rel, basis: e.basis, review: e.review, seq: e.seq,
             screening: !!e.screening, st: types[e.source] || "PERSON", tt: types[e.target] || "PERSON", bend: bend,
             label: (e.basis === "disputed" ? "✕ " : e.basis === "unverified" ? "? " : "") + e.label };
  }
  function statusClass(n) { return STATUS_CLASS[n.status] || ""; }

  function validPayload(p) {
    if (!p || !Array.isArray(p.nodes) || !Array.isArray(p.edges)) { return null; }
    var nodes = p.nodes.filter(function (n) { return n && typeof n.id === "string" && ID_RE.test(n.id) && PALETTE[n.type]; });
    var types = {};
    nodes.forEach(function (n) { types[n.id] = n.type; n.label = String(n.label || n.id); });
    var edges = p.edges.filter(function (e) {
      return e && typeof e.id === "string" && ID_RE.test(e.id) && types[e.source] && types[e.target] &&
        e.source !== e.target;
    });
    edges.forEach(function (e) { e.label = String(e.label || ""); });
    return { nodes: nodes, edges: edges, types: types, truncated: !!p.truncated };
  }

  // ---------------------------------------------------------------- viewport

  function visible() { return cy.elements().not(".hidden, .unfocused"); }

  function fitView(anim) {
    var eles = visible();
    if (eles.empty()) { return; }
    var bb = eles.boundingBox();
    var w = cy.width(), h = cy.height(), pad = 56;
    var zoom = Math.min(MAX_FIT_ZOOM, (w - 2 * pad) / Math.max(bb.w, 1), (h - 2 * pad) / Math.max(bb.h, 1));
    zoom = Math.max(cy.minZoom(), zoom);
    var pan = { x: w / 2 - zoom * (bb.x1 + bb.w / 2), y: h / 2 - zoom * (bb.y1 + bb.h / 2) };
    programmatic++;
    if (anim && motion()) {
      cy.animate({ zoom: zoom, pan: pan }, { duration: 550, easing: "ease-in-out-cubic",
        complete: function () { programmatic--; } });
    } else {
      cy.viewport({ zoom: zoom, pan: pan });
      programmatic--;
    }
  }

  function runLayout(mode, then) {
    if (!cy || cy.nodes().length === 0) { return; }
    var layout = visible().layout({ name: "cose", animate: motion() && mode !== "initial", animationDuration: 650,
      fit: false, randomize: false, nodeRepulsion: function () { return 9000; },
      idealEdgeLength: function () { return 78; }, nodeOverlap: 16, gravity: 1.4, numIter: 2000 });
    layout.one("layoutstop", function () { if (then) { then(); } });
    layout.run();
  }

  // ---------------------------------------------------------------- applying a refresh

  function placeNear(id, edges, placed) {
    for (var i = 0; i < edges.length; i++) {
      var e = edges[i];
      var other = e.source === id ? e.target : (e.target === id ? e.source : null);
      if (other && placed[other]) {
        var base = placed[other];
        var angle = (hash(id) % 360) * Math.PI / 180;
        var r = 85 + (hash(id + "r") % 45);
        return { x: base.x + r * Math.cos(angle), y: base.y + r * Math.sin(angle) };
      }
    }
    var ext = cy.extent();
    var a = (hash(id) % 360) * Math.PI / 180;
    return { x: (ext.x1 + ext.x2) / 2 + 170 * Math.cos(a), y: (ext.y1 + ext.y2) / 2 + 170 * Math.sin(a) };
  }

  function seedPosition(n) {
    // A repeatable start for the first layout: the designated person in the middle, others on rings by type,
    // spread by a hash of their ID. The same graph therefore lays out the same way on every load.
    if (n.type === "DESIGNATED_PERSON") { return { x: 0, y: 0 }; }
    var ring = { SANCTIONS_DESIGNATION: 120, CUSTOMER: 260, PERSON: 160, ORGANIZATION: 330, ACCOUNT: 420,
                 TRANSACTION: 480, ADDRESS: 380, EVIDENCE: 200 }[n.type] || 300;
    var a = (hash(n.id) % 3600) / 3600 * 2 * Math.PI;
    return { x: ring * Math.cos(a), y: ring * Math.sin(a) };
  }

  function apply(p) {
    var initial = cy.elements().length === 0;
    var nodeMap = {}, edgeMap = {};
    p.nodes.forEach(function (n) { nodeMap[n.id] = n; });
    p.edges.forEach(function (e) { edgeMap[e.id] = e; });
    var added = [];
    var newNodes = 0;
    cy.batch(function () {
      cy.edges().forEach(function (e) { if (!edgeMap[e.id()]) { e.remove(); } });
      cy.nodes().forEach(function (n) { if (!nodeMap[n.id()]) { n.remove(); } });
      cy.nodes().forEach(function (n) {
        var d = nodeMap[n.id()];
        n.data(nodeData(d));
        n.removeClass(STATUS_CLASSES);
        if (statusClass(d)) { n.addClass(statusClass(d)); }
      });
      cy.edges().forEach(function (e) { e.data(edgeData(edgeMap[e.id()], p.types)); });

      var placed = {};
      cy.nodes().forEach(function (n) { placed[n.id()] = n.position(); });
      p.nodes.filter(function (n) { return cy.getElementById(n.id).empty(); })
        .sort(function (a, b) { return a.seq - b.seq; })
        .forEach(function (n) {
          var pos = initial ? seedPosition(n) : placeNear(n.id, p.edges, placed);
          placed[n.id] = pos;
          var cls = [statusClass(n)];
          if (!initial && motion()) { cls.push("entering"); }
          var ele = cy.add({ group: "nodes", data: nodeData(n), position: pos, classes: cls.join(" ").trim() });
          added.push({ ele: ele, seq: n.seq });
          newNodes++;
        });
      p.edges.forEach(function (e) {
        if (cy.getElementById(e.id).empty()) {
          var ele = cy.add({ group: "edges", data: edgeData(e, p.types),
                             classes: (!initial && motion()) ? "entering" : "" });
          added.push({ ele: ele, seq: e.seq + 0.5 });
        }
      });
    });

    if (initial) {
      if (cy.nodes().length) { runLayout("initial", function () { fitView(false); }); }
      return;
    }
    if (!added.length) { return; }
    var step = 0;
    if (motion()) {
      added.sort(function (a, b) { return a.seq - b.seq; });
      step = Math.min(140, 2400 / added.length);
      added.forEach(function (item, i) {
        setTimeout(function () {
          if (item.ele.removed()) { return; }
          item.ele.style("opacity", 0);
          item.ele.removeClass("entering");
          item.ele.animate({ style: { opacity: 1 } }, { duration: 450, easing: "ease-out-cubic",
            complete: function () { if (!item.ele.removed()) { item.ele.removeStyle("opacity"); } } });
        }, i * step);
      });
    }
    if (!userMoved) {
      // Nobody has moved the view: keep the growing graph tidy and in frame. Once they have, leave it alone.
      var settle = function () {
        if (userMoved) { return; }
        if (newNodes >= 4) { runLayout("grow", function () { fitView(true); }); } else { fitView(true); }
      };
      if (step) { setTimeout(settle, Math.min(added.length * step, 2400) + 200); } else { settle(); }
    }
  }

  function applyFilters(filters) {
    var nodeTypes = filters.nodeTypes || Object.keys(PALETTE);
    var relTypes = filters.relTypes || null;
    cy.batch(function () {
      cy.elements().removeClass("hidden");
      cy.nodes().forEach(function (n) {
        var t = n.data("type");
        if (nodeTypes.indexOf(t) < 0 || (t === "TRANSACTION" && filters.showTransactions === false)) { n.addClass("hidden"); }
      });
      cy.edges().forEach(function (e) {
        var b = e.data("basis");
        if ((relTypes && e.data("rel") !== "SUPPORTED_BY" && relTypes.indexOf(e.data("rel")) < 0) ||
            (filters.showUnverified === false && (b === "unverified" || b === "inferred"))) { e.addClass("hidden"); }
      });
    });
  }

  function applyFocus() {
    cy.batch(function () {
      cy.elements().removeClass("unfocused");
      var sel = cy.$("node:selected");
      if (!focusMode || sel.empty()) { return; }
      cy.elements().not(sel.closedNeighborhood().closedNeighborhood()).addClass("unfocused");
    });
  }

  function flow() {
    // A slow dash running along a highlighted path, so the eye follows it. Off under reduced motion.
    if (flowTimer) { clearInterval(flowTimer); flowTimer = null; }
    cy.edges().removeStyle("line-dash-offset");
    var edges = cy.$("edge.hl");
    if (edges.empty() || !motion()) { return; }
    var offset = 0;
    flowTimer = setInterval(function () {
      offset = (offset - 1) % 160;
      edges.style("line-dash-offset", offset);
    }, 45);
  }

  function applyHighlight(hl) {
    var key = JSON.stringify(hl || {});
    if (key === lastHighlight) { return; }
    lastHighlight = key;
    cy.batch(function () {
      cy.elements().removeClass("faded hl");
      var nodes = (hl && hl.nodes) || [], edges = (hl && hl.edges) || [];
      if (!nodes.length && !edges.length) { return; }
      cy.elements().addClass("faded");
      nodes.concat(edges).forEach(function (id) {
        var ele = cy.getElementById(String(id));
        if (ele.nonempty()) { ele.removeClass("faded").addClass("hl"); }
      });
    });
    flow();
    var hit = cy.$(".hl");
    if (hit.nonempty()) {
      programmatic++;
      cy.animate({ fit: { eles: hit, padding: 70 } }, { duration: motion() ? 500 : 0,
        complete: function () { programmatic--; } });
    }
  }

  function applyFocusNode(id, token) {
    if (!id || token === lastFocusToken) { return; }
    lastFocusToken = token;
    var ele = cy.getElementById(String(id));
    if (ele.empty()) { return; }
    cy.elements().unselect();
    ele.select();
    programmatic++;
    cy.animate({ center: { eles: ele }, zoom: Math.max(cy.zoom(), 1) }, { duration: motion() ? 450 : 0,
      complete: function () { programmatic--; } });
  }

  function updateStatus(p) {
    var nodes = cy.nodes().not(".hidden, .unfocused").length;
    var edges = cy.edges().not(".hidden, .unfocused").length;
    document.getElementById("status").textContent = nodes + " entities · " + edges + " relationships" +
      (p.truncated ? " · limit reached, showing the earliest" : "") + (userMoved ? "" : " · following");
    document.getElementById("empty").style.display = cy.nodes().length ? "none" : "flex";
  }

  function themeFrom(t) {
    if (!t) { return false; }
    var key = [t.base, t.textColor, t.backgroundColor].join("|");
    if (key === themeKey) { return false; }
    themeKey = key;
    dark = t.base ? t.base === "dark" : true;
    fg = dark ? "#e8ecf4" : "#1e293b";
    muted = dark ? "#9aa5b8" : "#5b6577";
    pill = dark ? "rgba(10,14,24,0.78)" : "rgba(255,255,255,0.85)";
    document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
    return true;
  }

  // ---------------------------------------------------------------- lifecycle

  function buildLegend() {
    // The legend uses the same icons and colours as the canvas, built from the constants above.
    var box = document.getElementById("legend-types");
    Object.keys(PALETTE).forEach(function (t) {
      var row = document.createElement("div");
      row.className = "row";
      var sw = document.createElement("span");
      sw.className = "sw";
      sw.style.setProperty("--a", PALETTE[t][0]);
      sw.style.setProperty("--b", PALETTE[t][1]);
      sw.style.setProperty("--glow", PALETTE[t][2]);
      sw.innerHTML = iconSvg(t, ICONS[t][1], 11);  // constant markup defined in this file, never data
      row.appendChild(sw);
      row.appendChild(document.createTextNode(TYPE_LABEL[t]));
      box.appendChild(row);
    });
  }

  function init(height) {
    buildLegend();
    document.getElementById("cy").style.height = height + "px";
    cy = cytoscape({ container: document.getElementById("cy"), style: style(), minZoom: 0.15, maxZoom: 3,
      boxSelectionEnabled: false, selectionType: "single" });
    cy.on("viewport", function () {
      if (!programmatic && !userMoved) { userMoved = true; updateStatus(lastParsed); }
    });
    cy.on("tap", "node", function (ev) {
      cy.elements().unselect();
      ev.target.select();
      applyFocus();
      setValue({ kind: "node", id: ev.target.id(), t: Date.now() });
    });
    cy.on("tap", "edge", function (ev) {
      cy.elements().unselect();
      ev.target.select();
      var id = ev.target.id();
      setValue({ kind: id.indexOf("SUP|") === 0 ? "evidence" : "edge", id: id, t: Date.now() });
    });
    cy.on("tap", function (ev) {
      if (ev.target === cy) { setValue({ kind: "none", id: null, t: Date.now() }); }
    });
    document.getElementById("fit").onclick = function () { userMoved = false; fitView(true); updateStatus(lastParsed); };
    document.getElementById("relayout").onclick = function () {
      userMoved = false;
      runLayout("button", function () { fitView(true); });
      updateStatus(lastParsed);
    };
    document.getElementById("focus").onclick = function () {
      focusMode = !focusMode;
      this.setAttribute("aria-pressed", focusMode ? "true" : "false");
      this.textContent = focusMode ? "Show all" : "Focus selection";
      applyFocus();
      updateStatus(lastParsed);
    };
  }

  function render(args, theme) {
    var themeChanged = themeFrom(theme);
    var parsed;
    try { parsed = validPayload(JSON.parse(args.payload || "{}")); } catch (err) { parsed = null; }
    if (!parsed) { parsed = { nodes: [], edges: [], types: {}, truncated: false }; }
    animate = args.animate !== false;
    statusLabels = args.statusLabels || {};
    if (!cy) { init(args.height || 600); }
    else if (themeChanged) { cy.style(style()); }
    apply(parsed);
    applyFilters(args.filters || {});
    if (args.selected && cy.$(":selected").empty()) {
      var restore = cy.getElementById(String(args.selected));
      if (restore.nonempty()) { restore.select(); }
    }
    applyFocus();
    applyHighlight(args.highlight);
    applyFocusNode(args.focus, args.focusToken);
    if (args.layoutToken !== undefined && lastLayoutToken !== null && args.layoutToken !== lastLayoutToken) {
      runLayout("button", function () { fitView(true); });
    }
    lastLayoutToken = args.layoutToken;
    lastParsed = parsed;
    updateStatus(parsed);
    setHeight();
  }

  window.addEventListener("message", function (ev) {
    var d = ev.data;
    if (!d || d.type !== "streamlit:render") { return; }
    try { render(d.args || {}, d.theme); } catch (err) {
      document.getElementById("status").textContent = "Graph error: " + err.message;
      if (window.console) { console.error(err); }
    }
  });
  post("streamlit:componentReady", { apiVersion: 1 });
  window.addEventListener("resize", function () { if (cy) { cy.resize(); } });
}());
