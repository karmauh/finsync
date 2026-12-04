(() => {
  const USE_TIMEOUT_MS = 10000;
  const PROBE_TIMEOUT_MS = 30000;
  const GAP_MS = 400;
  const RETRY_DELAYS_MS = [2000, 4000, 8000, 16000];
  const texts = { retry: "Try again" };
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const sortKeys = (v) => (v && typeof v === "object" && !Array.isArray(v) ? Object.fromEntries(Object.keys(v).sort().map((k) => [k, sortKeys(v[k])])) : v);
  const keyOf = (tool, input) => `${tool} ${JSON.stringify(sortKeys(input || {}))}`;
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const coded = (code, message) => Object.assign(new Error(message), { code });
  const withTimeout = (promise, ms) => Promise.race([promise, sleep(ms).then(() => { throw coded("timeout", "No answer in time"); })]);
  const use = (name) => (window.claude && typeof window.claude.use === "function" ? withTimeout(window.claude.use(name), USE_TIMEOUT_MS).catch(() => null) : Promise.resolve(null));
  const isRateLimited = (error) => error?.code === "rate_limited" || /rate limit/i.test(String(error?.message || ""));
  const isCancelled = (error) => error?.code === "cancelled" || /cancel/i.test(String(error?.message || ""));
  const describe = (error) => (error?.code && error.code !== "tool_error" ? `${error.code}${error.message ? `: ${error.message}` : ""}` : String(error?.message || error));

  function el(tag, attrs = {}, children = []) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (value === undefined || value === null || value === false) continue;
      if (key === "text") node.textContent = value;
      else if (key === "class") node.className = value;
      else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value === true ? "" : value);
    }
    for (const child of [].concat(children)) if (child !== null && child !== undefined) node.append(child);
    return node;
  }

  function state(target, kind, message, { retry, height } = {}) {
    const box = el("div", { class: `state ${kind}`, role: kind === "error" ? "alert" : "status" }, [el("p", { text: message })]);
    if (kind === "loading") {
      box.classList.add("skel");
      box.setAttribute("aria-busy", "true");
      if (height) box.style.minHeight = `${height}px`;
    }
    if (retry) box.append(el("button", { type: "button", text: texts.retry, onclick: retry }));
    target.replaceChildren(box);
  }

  function tiles(target, items) {
    target.replaceChildren(el("div", { class: "tiles" }, items.map((t) => el("div", { class: "tile" }, [el("span", { text: t.label }), el("b", { class: t.tone || "", text: t.value }), t.note ? el("span", { text: t.note }) : null]))));
  }

  function bars(target, rows) {
    const max = Math.max(1, ...rows.map((r) => Math.max(r.value, r.mark || 0)));
    target.replaceChildren(el("div", { class: "bars" }, rows.map((r) => {
      const fill = el("s", { class: r.over ? "over" : "" });
      fill.style.width = `${Math.max(0, (r.value / max) * 100)}%`;
      const track = el("i", { "aria-hidden": "true" }, [fill]);
      if (r.mark) {
        const mark = el("u");
        mark.style.left = `${(r.mark / max) * 100}%`;
        track.append(mark);
      }
      return el("div", { class: "bar" }, [el("span", { text: r.label }), track, el("em", { class: r.over ? "neg" : "", text: r.text })]);
    })));
  }

  function line(target, { labels, series, format }) {
    if (target._observer) target._observer.disconnect();
    const fig = el("div", { class: "fig", role: "img", "aria-label": series.map((s) => `${s.name}: ${s.values.map(format).join(", ")}`).join("; ") });
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    fig.append(svg);
    target.replaceChildren(fig, el("div", { class: "legend" }, series.map((s) => {
      const key = el("i");
      key.style.background = s.color;
      return el("span", {}, [key, s.name]);
    })));
    const draw = () => {
      const W = svg.clientWidth, H = svg.clientHeight;
      if (!W || !H) return;
      const narrow = W < 520, left = narrow ? 8 : 76, right = 16, top = 18, bottom = 28;
      const all = series.flatMap((s) => s.values);
      const hi = Math.max(0, ...all), lo = Math.min(0, ...all);
      const max = hi > 0 ? hi * 1.1 : 1, min = lo < 0 ? lo * 1.1 : 0;
      const n = labels.length;
      const x = (i) => (n < 2 ? (left + W - right) / 2 : left + (i * (W - left - right)) / (n - 1));
      const y = (v) => top + ((H - top - bottom) * (max - v)) / (max - min);
      const ticks = [...new Set([lo, 0, hi / 2, hi].map((v) => Math.round(v)))];
      let out = narrow ? "" : ticks.map((t) => `<line x1="${left}" x2="${W - right}" y1="${y(t)}" y2="${y(t)}" stroke="var(--line)"/><text x="${left - 8}" y="${y(t) + 4}" text-anchor="end">${esc(format(t))}</text>`).join("");
      out += labels.map((l, i) => `<text x="${x(i)}" y="${H - 6}" text-anchor="${n > 1 && narrow && i === 0 ? "start" : n > 1 && narrow && i === n - 1 ? "end" : "middle"}">${esc(l)}</text>`).join("");
      out += series.map((s) => `<polyline fill="none" stroke="${esc(s.color)}" stroke-width="${s.width || 2.5}" stroke-linejoin="round" points="${s.values.map((v, i) => `${x(i)},${y(v)}`).join(" ")}"/>` + s.values.map((v, i) => `<circle cx="${x(i)}" cy="${y(v)}" r="3.5" fill="${esc(s.color)}"/>`).join("")).join("");
      const first = series[0];
      if (first && first.values.length) {
        const i = first.values.length - 1;
        out += `<text x="${x(i) - 6}" y="${y(first.values[i]) - 10}" text-anchor="end" style="fill:var(--ink);font-weight:600">${esc(format(first.values[i]))}</text>`;
      }
      svg.innerHTML = out;
    };
    target._observer = new ResizeObserver(draw);
    target._observer.observe(svg);
  }

  function table(target, columns, rows, { stack = true, empty = "Nothing here.", retry } = {}) {
    if (!rows.length) return state(target, "empty", empty, { retry });
    const head = el("tr", {}, columns.map((c) => el("th", { class: c.num ? "num" : "", text: c.label })));
    const body = rows.map((r) => el("tr", {}, columns.map((c) => {
      const value = c.value(r);
      const cell = el("td", { class: [c.num ? "num" : "", c.wrap ? "wrap" : "", c.tone ? c.tone(r) : ""].join(" ").trim(), "data-l": c.label });
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value ?? "";
      return cell;
    })));
    const node = el("table", { class: stack ? "stack" : "" }, [el("thead", {}, head), el("tbody", {}, body)]);
    target.replaceChildren(stack ? node : el("div", { class: "scroll" }, node));
    return node;
  }

  async function connect({ server, probe, demo }) {
    const mcp = await use("mcp");
    let reason = "no mcp capability in this view";
    if (mcp) {
      try {
        const source = liveSource(mcp, server);
        await withTimeout(source.read(probe.tool, probe.input || {}), PROBE_TIMEOUT_MS);
        return source;
      } catch (error) {
        reason = describe(error);
        console.warn("Live source unavailable, using demo data", error);
      }
    }
    const source = await demoSource(demo);
    source.reason = reason;
    return source;
  }

  function deliver(handler, payload, error) {
    try {
      handler(payload, error || null);
    } catch (thrown) {
      console.error(thrown);
      if (!error) try { handler(null, thrown); } catch (again) { console.error(again); }
    }
  }

  function liveSource(mcp, server) {
    const cache = new Map();
    let queue = Promise.resolve();
    let generation = 0;
    const call = async (tool, input) => {
      for (let attempt = 0; ; attempt++) {
        try {
          return (await mcp.callTool(server, tool, input)).payload;
        } catch (error) {
          if (!isRateLimited(error) || attempt >= RETRY_DELAYS_MS.length) throw error;
          await sleep(RETRY_DELAYS_MS[attempt]);
        }
      }
    };
    const enqueue = (tool, input, stale) => {
      const run = queue.then(() => {
        if (stale && stale()) throw coded("stale", "Superseded");
        return call(tool, input);
      });
      queue = run.then(() => sleep(GAP_MS), (error) => (error?.code === "stale" ? null : sleep(GAP_MS)));
      return run;
    };
    const cached = (tool, input, stale) => {
      const key = keyOf(tool, input);
      if (!cache.has(key)) {
        const pending = enqueue(tool, input, stale);
        cache.set(key, pending);
        pending.catch(() => { if (cache.get(key) === pending) cache.delete(key); });
      }
      return cache.get(key);
    };
    return {
      mode: "live",
      today: new Date(),
      watch(tool, input, handler) {
        const mine = generation;
        const attempt = () => cached(tool, input, () => mine !== generation).then(
          (payload) => { if (mine === generation) deliver(handler, payload); },
          (error) => {
            if (mine !== generation) return;
            if (error?.code === "stale") return attempt();
            deliver(handler, null, error);
          },
        );
        attempt();
      },
      read: (tool, input) => cached(tool, input),
      async act(tool, input) {
        const result = await enqueue(tool, input);
        cache.clear();
        return result;
      },
      unwatchAll() { generation++; },
      refresh() { generation++; cache.clear(); },
    };
  }

  async function demoSource(url) {
    const response = await fetch(url);
    if (!response.ok) throw new Error(`Demo data: HTTP ${response.status}`);
    const data = await response.json();
    const find = (tool, input) => {
      const key = keyOf(tool, input);
      const call = data.calls.find((c) => keyOf(c.tool, c.input) === key);
      if (!call) throw coded("no_demo", `No demo data for ${tool}`);
      return structuredClone(call.result);
    };
    const [y, m, d] = data.generated_at.slice(0, 10).split("-").map(Number);
    return {
      mode: "demo",
      today: new Date(y, m - 1, d),
      watch(tool, input, handler) {
        let payload;
        try { payload = find(tool, input); } catch (error) { return deliver(handler, null, error); }
        deliver(handler, payload);
      },
      async read(tool, input) { return find(tool, input); },
      async act() { throw coded("demo", "Actions are off in demo mode."); },
      unwatchAll() {},
      refresh() {},
    };
  }

  function chat(panel, { instructions, tools, intro, labels = {} }) {
    const t = { title: "Ask Claude", placeholder: "Ask about your spending", question: "Question", ask: "Ask", thinking: "Thinking…", limited: "Too many questions right now. Try again in a minute.", failed: "No answer:", unavailable: "Chat is not available in this view.", ...labels };
    const log = el("div", { class: "log", "aria-live": "polite" }, [el("p", { class: "note", text: intro })]);
    const input = el("input", { type: "text", id: "chat-input", placeholder: t.placeholder, "aria-label": t.question, autocomplete: "off" });
    const send = el("button", { class: "primary", type: "submit", text: t.ask });
    const history = [];
    const scroll = () => { log.scrollTop = log.scrollHeight; };
    const hide = () => { panel.hidden = true; panel.parentElement.classList.add("nochat"); };
    let busy = false;
    const form = el("form", {
      onsubmit: async (e) => {
        e.preventDefault();
        const question = input.value.trim();
        if (!question || busy) return;
        busy = true;
        send.disabled = true;
        try {
          const sample = await use("sample");
          if (!sample) {
            log.append(el("p", { class: "note", text: t.unavailable }));
            return;
          }
          input.value = "";
          log.append(el("div", { class: "msg me", text: question }));
          const answer = el("div", { class: "msg", text: t.thinking });
          log.append(answer);
          scroll();
          history.push({ role: "user", content: history.length ? question : `${instructions}\n\n${question}` });
          try {
            const result = await sample(history, { cache: false, tools, onText: ({ text }) => { answer.textContent = text; scroll(); } });
            answer.textContent = result.text;
            history.push({ role: "assistant", content: result.text });
          } catch (error) {
            history.pop();
            input.value = question;
            if (error?.code === "not_granted") return hide();
            answer.textContent = error?.code === "rate_limited" ? t.limited : `${t.failed} ${error?.message || error}`;
          }
        } finally {
          busy = false;
          send.disabled = false;
          scroll();
        }
      },
    }, [input, send]);
    panel.replaceChildren(el("h3", { text: t.title }), log, form);
  }

  function router(tabs, onShow) {
    const nav = document.querySelector(".tabs");
    nav.replaceChildren(...tabs.map((t) => el("a", { href: `#${t.id}`, text: t.label })));
    const show = () => {
      const id = tabs.some((t) => t.id === location.hash.slice(1)) ? location.hash.slice(1) : tabs[0].id;
      for (const a of nav.children) {
        if (a.getAttribute("href") === `#${id}`) a.setAttribute("aria-current", "page");
        else a.removeAttribute("aria-current");
      }
      for (const t of tabs) document.getElementById(`view-${t.id}`).hidden = t.id !== id;
      onShow(id);
    };
    addEventListener("hashchange", show);
    show();
  }

  window.Shell = { el, esc, state, tiles, bars, line, table, connect, chat, router, use, texts, isCancelled, describe };
})();
