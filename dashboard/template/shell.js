(() => {
  const LIVE_TIMEOUT_MS = 10000;
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const same = (a, b) => JSON.stringify(sortKeys(a)) === JSON.stringify(sortKeys(b));
  const sortKeys = (v) => (v && typeof v === "object" && !Array.isArray(v) ? Object.fromEntries(Object.keys(v).sort().map((k) => [k, sortKeys(v[k])])) : v);
  const withTimeout = (promise, ms) => Promise.race([promise, new Promise((_, reject) => setTimeout(() => reject(new Error("timeout")), ms))]);
  const use = (name) => (window.claude && typeof window.claude.use === "function" ? withTimeout(window.claude.use(name), LIVE_TIMEOUT_MS).catch(() => null) : Promise.resolve(null));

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

  function state(target, kind, message) {
    target.replaceChildren(el("p", { class: kind === "error" ? "state error" : "state", role: kind === "error" ? "alert" : "status", text: message }));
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
    target.replaceChildren();
    const fig = el("div", { class: "fig", role: "img", "aria-label": series.map((s) => `${s.name}: ${s.values.map(format).join(", ")}`).join("; ") });
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    fig.append(svg);
    target.append(fig, el("div", { class: "legend" }, series.map((s) => {
      const key = el("i");
      key.style.background = s.color;
      return el("span", {}, [key, s.name]);
    })));
    const draw = () => {
      const W = svg.clientWidth, H = svg.clientHeight;
      if (!W || !H) return;
      const narrow = W < 520, left = narrow ? 8 : 70, right = 16, top = 16, bottom = 28;
      const all = series.flatMap((s) => s.values);
      const max = Math.max(1, ...all) * 1.1;
      const x = (i) => left + (labels.length < 2 ? 0 : (i * (W - left - right)) / (labels.length - 1));
      const y = (v) => top + (H - top - bottom) * (1 - v / max);
      const ticks = [0, max / 2, (max / 1.1)].map((v) => Math.round(v));
      let out = narrow ? "" : ticks.map((t) => `<line x1="${left}" x2="${W - right}" y1="${y(t)}" y2="${y(t)}" stroke="var(--line)"/><text x="${left - 8}" y="${y(t) + 4}" text-anchor="end">${esc(format(t))}</text>`).join("");
      out += labels.map((l, i) => `<text x="${x(i)}" y="${H - 6}" text-anchor="${i === 0 && narrow ? "start" : i === labels.length - 1 && narrow ? "end" : "middle"}">${esc(l)}</text>`).join("");
      out += series.map((s) => `<polyline fill="none" stroke="${esc(s.color)}" stroke-width="${s.width || 2.5}" stroke-linejoin="round" points="${s.values.map((v, i) => `${x(i)},${y(v)}`).join(" ")}"/>` + s.values.map((v, i) => `<circle cx="${x(i)}" cy="${y(v)}" r="3.5" fill="${esc(s.color)}"/>`).join("")).join("");
      const last = series[0];
      if (last && last.values.length) {
        const i = last.values.length - 1;
        out += `<text x="${x(i) - 6}" y="${y(last.values[i]) - 10}" text-anchor="end" style="fill:var(--ink);font-weight:600">${esc(format(last.values[i]))}</text>`;
      }
      svg.innerHTML = out;
    };
    const lineObserver = new ResizeObserver(draw);
    lineObserver.observe(svg);
  }

  function table(target, columns, rows, { stack = true, empty = "Nothing here." } = {}) {
    if (!rows.length) return state(target, "empty", empty);
    const head = el("tr", {}, columns.map((c) => el("th", { class: c.num ? "num" : "", text: c.label })));
    const body = rows.map((r) => el("tr", {}, columns.map((c) => {
      const value = c.value(r);
      const cell = el("td", { class: [c.num ? "num" : "", c.tone ? c.tone(r) : ""].join(" ").trim(), "data-l": c.label });
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value ?? "";
      return cell;
    })));
    target.replaceChildren(el("div", { class: stack ? "" : "scroll" }, el("table", { class: stack ? "stack" : "" }, [el("thead", {}, head), el("tbody", {}, body)])));
  }

  async function connect({ server, probe, demo }) {
    const mcp = await use("mcp");
    if (mcp) {
      try {
        await withTimeout(mcp.callTool(server, probe.tool, probe.input || {}), LIVE_TIMEOUT_MS);
        return liveSource(mcp, server);
      } catch (error) {
        console.warn("Live source unavailable, using demo data", error);
      }
    }
    return demoSource(demo);
  }

  function liveSource(mcp, server) {
    const watches = [];
    return {
      mode: "live",
      today: new Date(),
      watch(tool, input, handler) {
        const stop = mcp.watchTool(server, tool, input, (event) => {
          if (event.type === "data") handler(event.result.payload, null, event.result.cache);
          else if (event.type === "error") handler(null, event.error || new Error("Tool error"));
        });
        watches.push(stop);
      },
      async read(tool, input) {
        return (await mcp.callTool(server, tool, input)).payload;
      },
      async act(tool, input) {
        return (await mcp.callTool(server, tool, input)).payload;
      },
      unwatchAll() {
        for (const stop of watches.splice(0)) {
          if (typeof stop === "function") stop();
          else if (stop && typeof stop.unsubscribe === "function") stop.unsubscribe();
        }
      },
    };
  }

  async function demoSource(url) {
    const response = await fetch(url);
    if (!response.ok) throw new Error(`Demo data: HTTP ${response.status}`);
    const data = await response.json();
    const find = (tool, input) => {
      const call = data.calls.find((c) => c.tool === tool && same(c.input, input));
      if (!call) throw new Error(`No demo data for ${tool}`);
      return structuredClone(call.result);
    };
    const [y, m, d] = data.generated_at.slice(0, 10).split("-").map(Number);
    return {
      mode: "demo",
      today: new Date(y, m - 1, d),
      watch(tool, input, handler) {
        try { handler(find(tool, input), null, null); } catch (error) { handler(null, error); }
      },
      async read(tool, input) { return find(tool, input); },
      async act() { throw new Error("Actions are off in demo mode."); },
      unwatchAll() {},
    };
  }

  function chat(panel, { instructions, tools, intro }) {
    const log = el("div", { class: "log", "aria-live": "polite" }, [el("p", { class: "note", text: intro })]);
    const input = el("input", { type: "text", id: "chat-input", placeholder: "Ask about your spending", "aria-label": "Question" });
    const send = el("button", { class: "primary", type: "submit", text: "Ask" });
    const history = [];
    let busy = false;
    const form = el("form", {
      onsubmit: async (e) => {
        e.preventDefault();
        const question = input.value.trim();
        if (!question || busy) return;
        const sample = await use("sample");
        if (!sample) { panel.hidden = true; panel.parentElement.classList.add("nochat"); return; }
        busy = true; send.disabled = true; input.value = "";
        log.append(el("div", { class: "msg me", text: question }));
        const answer = el("div", { class: "msg", text: "Thinking…" });
        log.append(answer);
        history.push({ role: "user", content: history.length ? question : `${instructions}\n\n${question}` });
        try {
          const result = await sample(history, { cache: false, tools, onText: ({ text }) => { answer.textContent = text; } });
          answer.textContent = result.text;
          history.push({ role: "assistant", content: result.text });
        } catch (error) {
          history.pop();
          if (error && error.code === "not_granted") { panel.hidden = true; panel.parentElement.classList.add("nochat"); }
          answer.textContent = error && error.code === "rate_limited" ? "Too many questions right now. Try again in a minute." : `No answer: ${error?.message || error}`;
        } finally {
          busy = false; send.disabled = false; log.scrollTop = log.scrollHeight;
        }
      },
    }, [input, send]);
    panel.replaceChildren(el("h3", { text: "Ask Claude" }), log, form);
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

  window.Shell = { el, esc, state, tiles, bars, line, table, connect, chat, router, use };
})();
