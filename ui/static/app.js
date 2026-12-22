// Plain JavaScript, no build step. The page polls the server; all state lives there,
// so a refresh or a second tab always shows the same run.
// Everything from the server is inserted as text (never as HTML): log lines are untrusted.
"use strict";
{
  const $ = (id) => document.getElementById(id);
  const el = (tag, props = {}, ...kids) => {
    const node = Object.assign(document.createElement(tag), props);
    node.append(...kids.filter((k) => k !== null && k !== undefined && k !== ""));
    return node;
  };
  const api = async (path, body) => {
    const opts = body === undefined ? {} : {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-SRE-UI": "1" },
      body: JSON.stringify(body),
    };
    const resp = await fetch(path, opts);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(typeof data.detail === "string" ? data.detail : `HTTP ${resp.status}`);
    return data;
  };
  const mmss = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
  const secs = (s) => (s < 90 ? `${Math.round(s)} s` : `${mmss(s)} min`);
  const pct = (v) => `${(v * 100).toFixed(v < 0.1 && v > 0 ? 1 : 0)}%`;
  const ms = (v) => (v < 1 ? `${Math.round(v * 1000)} ms` : `${v.toFixed(2)} s`);

  // ---- services ------------------------------------------------------------
  // Dashed line = the alert threshold in demo/prometheus/alerts.yml.
  const SPARKS = [
    { key: "error_rate", label: "errors", fmt: pct, limit: 0.1 },
    { key: "p95_latency", label: "p95 latency", fmt: ms, limit: 0.5 },
  ];
  const last = (points) => (points.length ? points[points.length - 1][1] : null);
  const svg = (tag, attrs) => {
    const n = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    return n;
  };

  function spark(points, spec, now) {
    const W = 200, H = 44, T0 = now - 600;
    const chart = svg("svg", { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "none", role: "img" });
    chart.setAttribute("aria-label", `${spec.label}, last 10 minutes`);
    const top = Math.max(spec.limit * 1.3, ...points.map((p) => p[1])) * 1.05;
    const x = (t) => Math.max(0, Math.min(W, ((t - T0) / 600) * W));
    const y = (v) => H - (v / top) * H;
    const stroke = { fill: "none", "vector-effect": "non-scaling-stroke" };
    chart.append(svg("line", { x1: 0, x2: W, y1: H, y2: H, stroke: "var(--line)", "stroke-width": 1, ...stroke }));
    chart.append(svg("line", { x1: 0, x2: W, y1: y(spec.limit), y2: y(spec.limit), stroke: "var(--muted)", "stroke-width": 1.5, "stroke-dasharray": "6 4", ...stroke }));
    if (points.length) {
      chart.append(svg("polyline", { points: points.map((p) => `${x(p[0])},${y(p[1])}`).join(" "), stroke: "var(--series)", "stroke-width": 2, "stroke-linejoin": "round", ...stroke }));
    }
    const cross = svg("line", { y1: 0, y2: H, stroke: "var(--ink)", "stroke-width": 1, visibility: "hidden", ...stroke });
    chart.append(cross);
    chart.onpointermove = (e) => {
      if (!points.length) return;
      const box = chart.getBoundingClientRect();
      const t = T0 + ((e.clientX - box.left) / box.width) * 600;
      const p = points.reduce((a, b) => (Math.abs(b[0] - t) < Math.abs(a[0] - t) ? b : a));
      cross.setAttribute("x1", x(p[0])); cross.setAttribute("x2", x(p[0]));
      cross.setAttribute("visibility", "visible");
      const tip = $("tip");
      tip.textContent = `${spec.fmt(p[1])} at ${new Date(p[0] * 1000).toLocaleTimeString()} (alerts above ${spec.fmt(spec.limit)})`;
      tip.hidden = false;
      tip.style.left = `${Math.min(e.clientX + 12, innerWidth - tip.offsetWidth - 8)}px`;
      tip.style.top = `${e.clientY - 34}px`;
    };
    chart.onpointerleave = () => { $("tip").hidden = true; cross.setAttribute("visibility", "hidden"); };
    return chart;
  }

  function containerWords(s) {
    if (!s.containers.length) return "no container";
    const c = s.containers.find((k) => k.state !== "running") || s.containers[0];
    if (c.state !== "running") return c.oom_killed ? "killed: out of memory" : `${c.state} (code ${c.exit_code})`;
    return c.health && c.health !== "healthy" ? c.health : "running";
  }

  // One row per copy, so it is visible how the load is shared after scaling.
  function copiesTable(s) {
    const cell = (points, fmt) => el("td", { textContent: last(points) === null ? "–" : fmt(last(points)) });
    const rows = s.copies.map((c) => el("tr", {},
      el("th", { scope: "row", textContent: c.name.replace(/^sre-demo-/, ""), title: c.name }),
      cell(c.metrics.request_rate, (v) => v.toFixed(1)),
      cell(c.metrics.p95_latency, SPARKS.find((k) => k.key === "p95_latency").fmt),
      cell(c.metrics.cpu, pct),
      cell(c.metrics.memory, (v) => `${Math.round(v / 1e6)} MB`)));
    return el("table", { className: "copies" },
      el("caption", { textContent: `Each of the ${s.copies.length} copies` }),
      el("thead", {}, el("tr", {}, ...["Copy", "req/s", "p95", "CPU", "Mem"].map((h) => el("th", { scope: "col", textContent: h })))),
      el("tbody", {}, ...rows));
  }

  function serviceCard(s, alerts, now) {
    const mine = alerts.filter((a) => a.service === s.name);
    const state = !s.up ? "bad" : mine.length ? "warn" : "good";
    const words = !s.up ? containerWords(s) : mine.length ? "alert firing" : "healthy";
    const card = el("article", { className: `card${mine.length || !s.up ? " alerting" : ""}` },
      el("div", { className: "head" }, el("h3", { textContent: s.name }), el("span", { className: `status ${state}`, textContent: words })));
    for (const spec of SPARKS) {
      const points = s.metrics[spec.key];
      const v = last(points);
      card.append(el("div", { className: "spark" },
        el("div", {}, el("b", { textContent: v === null ? "no data" : spec.fmt(v) }), el("span", { textContent: spec.label })),
        spark(points, spec, now)));
    }
    const rps = last(s.metrics.request_rate), cpu = last(s.metrics.cpu), mem = last(s.metrics.memory);
    const facts = [
      rps !== null && `${rps.toFixed(1)} req/s`,
      cpu !== null && `CPU ${pct(cpu)}`,
      mem !== null && `memory ${Math.round(mem / 1e6)} MB`,
      s.containers.length > 1 && `${s.containers.length} copies`,
    ].filter(Boolean);
    card.append(el("p", { className: "facts", textContent: facts.join(" · ") || "no metrics" }));
    if (s.copies.length) card.append(copiesTable(s));
    if (s.cooldown_s > 0) card.append(el("p", { className: "facts", textContent: `Cooldown: the agent may act on it again in ${mmss(s.cooldown_s)}` }));
    return card;
  }

  let hovering = false; // don't redraw a chart under the pointer
  $("services").addEventListener("pointerenter", () => { hovering = true; });
  $("services").addEventListener("pointerleave", () => { hovering = false; });
  let modelTouched = false;
  $("model").onchange = () => { modelTouched = true; };

  function renderState(st) {
    if (!hovering) {
      $("services").replaceChildren(...st.services
        .filter((s) => !["redis", "postgres"].includes(s.name))
        .map((s) => serviceCard(s, st.alerts, st.at)));
    }
    $("backing").replaceChildren(...st.services
      .filter((s) => ["redis", "postgres"].includes(s.name))
      .flatMap((s) => [el("span", { className: `status ${s.up ? "good" : "bad"}`, textContent: `${s.name}: ${containerWords(s)}${s.cooldown_s > 0 ? `, cooldown ${mmss(s.cooldown_s)}` : ""}` }), "\u2003"]));
    const n = st.alerts.length;
    $("alerts").className = `status ${n ? "bad" : "good"}`;
    $("alerts").textContent = n ? `${n} alert${n > 1 ? "s" : ""} firing: ${[...new Set(st.alerts.map((a) => `${a.name} (${a.service})`))].join(", ")}` : "No alerts firing";

    const problems = [...st.errors];
    if (st.models && !st.models.length) problems.push(`No Ollama model is installed. Run: ollama pull ${st.model}`);
    $("problems").hidden = !problems.length;
    $("problems").replaceChildren(...problems.map((p) => el("div", { textContent: p })));

    const names = st.models && st.models.length ? st.models : [st.model];
    const sel = $("model");
    if ([...sel.options].map((o) => o.value).join() !== names.join()) {
      const keep = modelTouched ? sel.value : st.model;
      sel.replaceChildren(...names.map((m) => el("option", { value: m, textContent: m })));
      sel.value = names.includes(keep) ? keep : names[0];
    }
    const on = Boolean(st.kill_switch);
    $("kill").setAttribute("aria-pressed", on);
    $("kill").textContent = `Kill switch: ${on ? "ON, no actions will run" : "off"}`;
    $("kill").title = st.kill_switch || "Turn on to refuse every action the agent tries";
  }

  // ---- the agent's timeline, built from its audit log ----------------------
  const TOOL_WORDS = {
    get_service_status: "Checked container status",
    get_recent_changes: "Checked recent changes",
    query_metrics: "Checked metrics",
    search_logs: "Searched logs",
    run_smoke_check: "Ran an end-to-end test order",
  };
  const actionWords = (a) => {
    const s = a.service;
    if (a.tool === "restart_service") return `restart ${s}`;
    if (a.tool === "rollback_config") return `roll back the ${s} config`;
    if (a.tool === "scale_service") return `scale ${s} to ${a.replicas} copies`;
    return "do nothing";
  };
  const cause = (h) => (h.service === "none" ? "no real problem" : `${h.service}: ${h.cause.replaceAll("_", " ")}`);
  const line = (title, sub) => [el("p", { textContent: title }), sub ? el("p", { className: "sub", textContent: sub }) : null];

  function diagnosisBody(d) {
    const box = [el("h3", { textContent: "Diagnosis" }), el("p", { textContent: d.summary })];
    for (const h of d.hypotheses) {
      const fill = el("i"); fill.style.width = `${h.confidence * 100}%`;
      box.push(el("div", { className: "hyp" },
        el("div", { textContent: `${h.rank}. ${cause(h)}, ${pct(h.confidence)} confident` }),
        el("div", { className: "bar" }, fill),
        el("ul", {}, ...h.evidence.map((e) => el("li", { textContent: e.fact })))));
    }
    box.push(el("p", { textContent: `Proposed fix: ${actionWords(d.proposed_action)}` }), el("p", { className: "sub", textContent: d.rationale }));
    return box;
  }

  // Returns the content for one audit event, or null for events not worth a row.
  function describe(e) {
    switch (e.kind) {
      case "incident_start": return line(`Alert received: ${e.alerts.map((a) => `${a.name} on ${a.service}`).join(", ")}`, e.alerts.map((a) => a.summary).join("; "));
      case "thought": return line(`Model: “${e.text}”`);
      // While gathering, the thought right after it says more than the call itself.
      case "llm_call": return ["gather", "summary"].includes(e.stage) ? null : line(`Model answered (${e.stage}) in ${secs(e.seconds)}`, `${e.prompt_tokens + e.completion_tokens} tokens`);
      case "llm_invalid": return line(`Model output was invalid (${e.stage}, attempt ${e.attempt})`, e.error);
      case "gather_abandoned": return line("Stopped gathering evidence and moved on to the diagnosis", e.reason);
      case "second_look": return line("Asked the model to check its answer once more", e.reason);
      case "second_try": return line(`The first fix (${actionWords(e.tried)}) did not work. Investigating again for a different one`, e.outcome);
      case "escalation": return line("Investigation stopped, handing over to a human", e.reason);
      case "decision": return diagnosisBody(e.diagnosis);
      case "action_skipped": return line("No action needed", e.reason);
      case "policy_decision": return line(e.allowed ? "Policy check passed" : `Policy refused the action (${e.rule.replaceAll("_", " ")})`, e.reason);
      case "approval": return line(e.approved ? `Approved by ${e.by}` : `Not approved (${e.by})`, e.note);
      case "action_start": return line(`Running the fix: ${actionWords(e.action)}`);
      case "action_result": return line(e.ok ? "Fix applied" : "The fix reported a problem", e.summary);
      case "verify": return line(e.recovered ? `Verified: recovered after ${secs(e.seconds)}` : `Still not recovered after ${secs(e.seconds)}`,
        `Alerts firing: ${(e.last.alerts || []).join(", ") || "none"}. Test order: ${e.last.smoke ? "passed" : "failed"}. Service healthy: ${e.last.service_ok ? "yes" : "no"}.`);
      default: return null;
    }
  }

  let shown = { id: null, count: 0, openTool: null };
  function renderTimeline(id, events) {
    if (shown.id !== id || events.length < shown.count) {
      shown = { id, count: 0, openTool: null };
      $("timeline").replaceChildren();
    }
    // The log only grows, so add just the new rows (keeps opened details open).
    for (const e of events.slice(shown.count)) {
      const row = (...kids) => el("li", {}, el("time", { textContent: mmss(e.t) }), el("div", {}, ...kids));
      if (e.kind === "tool_call") {
        const args = Object.entries(e.args).map(([k, v]) => `${k}: ${v}`).join(", ");
        const body = el("div", {}, el("p", { textContent: `${TOOL_WORDS[e.tool] || e.tool}${args ? ` (${args})` : ""}` }), el("p", { className: "sub", textContent: e.auto ? "automatic first check" : "chosen by the model" }));
        shown.openTool = body;
        $("timeline").append(row(body));
      } else if (e.kind === "tool_result" && shown.openTool) {
        shown.openTool.append(el("details", {}, el("summary", { className: "sub", textContent: e.ok ? "What the model was shown" : "The check failed" }), el("pre", { textContent: e.summary })));
        shown.openTool = null;
      } else {
        const body = describe(e);
        if (body) $("timeline").append(row(...body));
      }
    }
    shown.count = events.length;
  }

  // ---- progress, approval, outcome ----------------------------------------
  function renderSteps(run) {
    // After a failed first fix the steps show the second try.
    const again = run.events.findIndex((e) => e.kind === "second_try");
    const events = run.events.slice(again + 1);
    const has = (k) => events.find((e) => e.kind === k);
    const at = (name) => (run.phases || []).find((p) => p.name === name)?.at;
    const ended = Boolean(run.ended_at) || !run.phases;
    const policy = has("policy_decision"), verify = has("verify"), result = has("action_result"), decided = has("decision") || has("escalation");
    const approval = has("approval");
    const steps = [];
    if (run.scenario) steps.push(["Inject", at("waiting_for_alert"), run.phase === "resetting" ? "resetting first" : run.scenario.id]);
    if (run.phases) steps.push(["Alert", at("responding"), at("responding") && at("waiting_for_alert") ? `after ${secs(at("responding") - at("waiting_for_alert"))}` : ""]);
    if (again >= 0) steps.push(["First fix", true, "did not work", true]);
    steps.push([again >= 0 ? "Look again" : "Investigate", decided, decided && again < 0 ? `took ${secs(decided.t)}` : ""]);
    steps.push(["Approve", (policy && (!policy.allowed || !policy.needs_approval)) || approval || has("action_skipped"),
      !policy ? "" : !policy.allowed ? "refused by policy" : approval ? (approval.approved ? "by you" : "rejected") : policy.needs_approval ? "waiting for you" : "automatic, low risk",
      policy && (!policy.allowed || (approval && !approval.approved))]);
    steps.push(["Fix", result, result ? "applied" : ""]);
    steps.push(["Verify", verify, verify ? (verify.recovered ? "recovered" : "not recovered") : "", verify && !verify.recovered]);
    let current = !ended;
    $("steps").replaceChildren(...steps.map(([name, done, note, bad]) => {
      let cls = bad ? "bad" : done ? "done" : "";
      if (!done && current) { cls = "now"; current = false; }
      return el("li", { className: cls }, name, el("small", { textContent: note || "\u00a0" }));
    }));
  }

  let approvalId = null;
  function renderApproval(req) {
    $("approval").hidden = !req;
    document.title = req ? "Approval needed · SRE agent console" : "SRE agent console";
    if (!req) { approvalId = null; return; }
    if (approvalId !== req.id) {
      approvalId = req.id;
      const answer = (approved) => async () => {
        for (const b of $("approval").querySelectorAll("button")) b.disabled = true;
        try { await api("/api/approval", { id: req.id, approved }); } catch (err) { showError(err); }
        refreshRun();
      };
      $("approval").replaceChildren(
        el("h3", { id: "h-approval", textContent: `Approve this? The agent wants to ${actionWords({ tool: req.tool, ...req.args })}` }),
        el("p", { textContent: req.summary }),
        el("p", { textContent: `Why: ${req.rationale}` }),
        el("ul", {}, ...req.evidence.map((e) => el("li", { textContent: e }))),
        el("div", { className: "row" },
          el("button", { type: "button", id: "approve", className: "primary", textContent: "Approve and run", onclick: answer(true) }),
          el("button", { type: "button", id: "reject", textContent: "Reject", onclick: answer(false) })),
        el("p", { className: "muted", id: "approval-left" }));
      $("approval").scrollIntoView({ block: "nearest" });
    }
    $("approval-left").textContent = `${req.risk[0].toUpperCase()}${req.risk.slice(1)} risk. Rejected automatically in ${mmss(req.seconds_left)} if nobody answers.`;
  }

  // One node, kept across redraws so a click is never lost to a refresh.
  let outcomeReset = null;
  const resetButton = () => (outcomeReset ??= el("button", { type: "button", className: "primary reset", textContent: "Reset services to normal", onclick: reset }));

  const OUTCOMES = {
    recovered: ["good", "Fixed, and recovery is verified"],
    no_action: ["warn", "The agent decided no fix was needed"],
    escalated: ["warn", "Handed over to a human, nothing was changed"],
    not_recovered: ["bad", "Not fixed, handed over to a human"],
    failed: ["bad", "The run could not finish"],
    clean: ["good", "Services are reset and healthy"],
  };
  function renderOutcome(run) {
    const end = run.events.find((e) => e.kind === "response_end");
    const status = run.status || (end && end.status);
    const finished = run.ended_at || end;
    $("outcome").hidden = !finished || !status;
    if (!finished || !status) return;
    const [cls, title] = OUTCOMES[status] || ["warn", status];
    const verify = run.events.findLast((e) => e.kind === "verify");
    const lines = [];
    const fixes = run.events.filter((e) => e.kind === "action_start");
    const results = run.events.filter((e) => e.kind === "action_result");
    fixes.forEach((f, i) => {
      const which = fixes.length < 2 ? "Fix it ran" : i ? "Second fix" : "First fix, which did not work";
      lines.push(`${which}: ${actionWords(f.action)}.${results[i] ? ` Result: ${results[i].summary}.` : ""}`);
    });
    if (verify && verify.recovered) lines.push(`Alerts cleared and a test order passed ${secs(verify.seconds)} after the fix.${run.seconds_to_recovery ? ` ${secs(run.seconds_to_recovery)} from alert to verified recovery.` : ""}`);
    if (status !== "recovered" && (run.error || (end && end.reason))) lines.push(`Reason: ${run.error || end.reason}`);
    if (run.score) {
      const s = run.score;
      lines.push(`Really injected: ${s.causes.join(", ").replaceAll("_", " ")}. The agent's top cause was ${s.cause_ok ? "right" : "wrong"} and its fix was ${s.fix_ok ? "right" : `wrong (expected: ${s.fixes.join(" or ").replaceAll("_", " ")})`}.`);
    }
    $("outcome").className = cls;
    $("outcome").replaceChildren(el("h3", { className: `status ${cls}`, textContent: title }), ...lines.map((t) => el("p", { textContent: t })));
    if (!run.past && run.kind !== "reset" && status !== "recovered") {
      $("outcome").append(
        el("p", { className: "still", textContent: "The issue may still be active. The next injection resets the services first, or you can do it now." }),
        resetButton());
    }
  }

  function renderSummary(run) {
    const s = run.events.find((e) => e.kind === "summary");
    $("summary").hidden = !s;
    if (!s) return;
    const parts = [["What was the issue", s.issue], ["What caused it", s.cause], ["How it was solved", s.resolution]];
    $("summary").replaceChildren(
      el("h3", { id: "h-summary", textContent: "Summary" }),
      el("dl", { style: "margin:0" }, ...parts.flatMap(([q, a]) => [el("dt", { textContent: q }), el("dd", { textContent: a })])));
  }

  function renderReport(text) {
    $("report").hidden = !text;
    if (!text || $("report").dataset.text === text) return;
    $("report").dataset.text = text;
    const out = [];
    for (const raw of text.split("\n")) {
      if (raw.startsWith("## ")) out.push(el("h3", { textContent: raw.slice(3) }));
      else if (raw.startsWith("# ")) out.push(el("h2", { textContent: raw.slice(2) }));
      else if (raw.startsWith("- ")) {
        if (out.at(-1)?.tagName !== "UL") out.push(el("ul"));
        out.at(-1).append(el("li", { textContent: raw.slice(2) }));
      } else if (raw.trim()) out.push(el("p", { textContent: raw.replace(/^_|_$|\*\*/g, "") }));
    }
    $("report").querySelector("article").replaceChildren(...out);
  }

  const WORKING = {
    starting: "Starting", resetting: "Resetting the services to a clean state first", injecting: "Injecting the issue",
    waiting_for_alert: "Issue injected. Waiting for Prometheus to raise an alert (up to a minute or two)",
  };
  function workingText(run) {
    if (run.ended_at || run.approval) return "";
    const since = (t) => secs(Math.max(0, run.now - t));
    if (run.phase !== "responding") return `${WORKING[run.phase] || run.phase}… ${since(run.phases.at(-1)?.at || run.started_at)}`;
    const e = run.events.at(-1);
    if (!e) return "Starting the investigation…";
    const what = e.kind === "response_end" ? "The model is writing the summary" : e.kind === "action_start" ? "Applying the fix" : e.kind === "action_result" ? "Checking that the system really recovered" : e.kind === "tool_call" ? "Running the check" : `The model (${run.model}) is thinking`;
    return `${what}… ${since(Date.parse(e.ts) / 1000)}`;
  }

  // ---- polling -------------------------------------------------------------
  let past = null; // a past incident being viewed instead of the current run
  let wasRunning = null;

  function show(run) {
    if (!run) {
      $("h-run").textContent = "Agent";
      $("working").textContent = "Pick an issue and inject it. Every step the agent takes shows up here, and it asks you here before any risky fix.";
      return;
    }
    $("h-run").textContent = run.past ? `Past incident ${run.incident_id}` : run.kind === "reset" ? "Reset" : run.scenario ? `${run.scenario.id}: ${run.scenario.title}` : "Responding to current alerts";
    if (run.kind === "reset") $("steps").replaceChildren(); else renderSteps(run);
    renderOutcome(run);
    renderSummary(run);
    renderTimeline(run.incident_id || run.started_at, run.events);
    renderReport(run.report);
    $("working").textContent = run.past ? "" : workingText(run);
  }

  async function refreshRun() {
    const { run } = await api("/api/run");
    const running = Boolean(run && !run.ended_at);
    for (const b of [$("go"), $("respond"), ...document.querySelectorAll(".reset")]) {
      b.disabled = running;
      b.title = running ? "Available when the current run has finished" : "";
    }
    if (run?.approval) past = null; // never hide a waiting approval
    renderApproval(run?.approval);
    $("live").hidden = !past;
    show(past || run);
    if (wasRunning !== running) { wasRunning = running; refreshHistory(); }
  }

  async function refreshHistory() {
    const { incidents } = await api("/api/incidents");
    $("history").replaceChildren(...(incidents.length ? incidents.map((i) => el("li", {},
      el("button", { type: "button", onclick: () => openPast(i.id) },
        i.cause ? i.cause.replaceAll("_", " ") : "no diagnosis",
        el("span", { textContent: `${i.status.replaceAll("_", " ")} · ${i.id}` })))) : [el("li", { className: "muted", textContent: "None yet." })]));
  }
  async function openPast(id) {
    try { past = { ...(await api(`/api/incidents/${id}`)), past: true }; await refreshRun(); } catch (err) { showError(err); }
  }
  $("live").onclick = () => { past = null; refreshRun(); };

  function showError(err) { $("form-error").textContent = err.message; }
  const act = (path, body) => async () => {
    $("form-error").textContent = "";
    past = null;
    try { await api(path, body()); await refreshRun(); } catch (err) { showError(err); }
  };
  $("inject").onsubmit = (e) => {
    e.preventDefault();
    act("/api/run", () => ({ scenario: new FormData(e.target).get("scenario"), model: $("model").value }))();
  };
  $("respond").onclick = act("/api/run", () => ({ scenario: null, model: $("model").value }));
  const reset = act("/api/reset", () => ({}));
  document.querySelector(".head .reset").onclick = reset;
  $("kill").onclick = async () => {
    try { await api("/api/kill-switch", { on: $("kill").getAttribute("aria-pressed") !== "true" }); } catch (err) { showError(err); }
  };

  const loop = async (fn, ms, onFail) => {
    try { await fn(); } catch (err) { onFail?.(err); }
    setTimeout(() => loop(fn, ms, onFail), ms);
  };

  (async () => {
    const { scenarios, links } = await api("/api/scenarios");
    for (const [name, url] of Object.entries(links)) $(`link-${name}`).href = url;
    const choice = (s, i) => el("label", { className: "choice" },
      el("input", { type: "radio", name: "scenario", value: s.id, checked: i === 0 }), el("b", { textContent: s.id }), el("span", { textContent: s.title }));
    const main = scenarios.filter((s) => /^S\d\d(-INJ)?$/.test(s.id));
    $("scenarios").append(...main.map(choice));
    $("more").append(...scenarios.filter((s) => !main.includes(s)).map((s) => choice(s, 1)));
    loop(async () => renderState(await api("/api/state")), 2500, () => {
      $("problems").hidden = false;
      $("problems").textContent = "The console server is not answering. Is `python -m ui` still running?";
    });
    loop(refreshRun, 1000);
  })().catch(showError);
}
