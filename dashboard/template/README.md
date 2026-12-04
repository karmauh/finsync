# Dashboard template

A shared layout for dashboards published as Claude artifacts that read a local MCP server.
Every dashboard built on it has the same header, tab row, sections, charts and chat panel.

## Files

- `shell.css`: layout, light and dark theme (`light-dark()` and `data-theme`), tiles, bar rows,
  line chart, tables (`.stack` cards on phones, `.scroll` for wide numeric tables), chat column.
- `shell.js`: defines `window.Shell`.

## Page skeleton

```html
<link rel="stylesheet" href="template/shell.css">
<header class="top"><span class="brand">name</span><span id="source" class="badge"></span></header>
<nav class="tabs" aria-label="Sections"></nav>
<div class="frame">
  <main><section id="view-overview" class="view">…</section></main>
  <aside id="chat" class="chat"></aside>
</div>
<script src="template/shell.js"></script>
```

Each tab `{id, label}` needs a `<section id="view-<id>" class="view">`. Tab ids use ASCII letters,
digits and hyphens and avoid names claude.ai reserves (`settings`, `sidebar`, `customize`,
`upgrade`, `downloads`, `comment-*`).

## Data source

`await Shell.connect({server, probe: {tool, input}, demo: "demo-data.json"})` returns a source:

- **live** when `claude.use("mcp")` resolves and the probe call succeeds within 10 seconds;
- **demo** otherwise, read from the demo file: `{"generated_at": "...", "calls": [{"tool", "input", "result"}]}`.
  A call matches on the tool name and the exact input.

The source has the same methods in both modes:

| Method | Use |
| --- | --- |
| `watch(tool, input, handler)` | display data; `handler(payload, error, cache)` |
| `read(tool, input)` | one fresh read, for example after an action |
| `act(tool, input)` | an action; always rejects in demo mode |
| `unwatchAll()` | before re-registering watches, for example on a month change |
| `mode`, `today` | `"live"` or `"demo"`; the reference date (the demo file's date in demo mode) |

## Helpers

- `Shell.el(tag, attrs, children)`: builds elements; text goes in through `textContent`.
- `Shell.state(target, "loading" | "error" | "empty", message)`.
- `Shell.tiles(target, [{label, value, note, tone}])`.
- `Shell.bars(target, [{label, value, text, mark, over}])`: HTML rows with percentage widths.
- `Shell.line(target, {labels, series: [{name, color, values, width}], format})`: SVG redrawn by `ResizeObserver`.
- `Shell.table(target, columns, rows, {stack, empty})`: columns are `{label, value(row), num, tone(row)}`.
- `Shell.router(tabs, onShow)`: hash routing.
- `Shell.chat(panel, {intro, instructions, tools, labels})`: chat through the `sample` capability,
  with `tools` as page functions; hidden when sampling is not granted. `labels` overrides the English
  texts (`title`, `placeholder`, `question`, `ask`, `thinking`, `limited`, `failed`).
- `Shell.use(name)`: `claude.use` with a 10 second limit, `null` outside Claude.

## A new dashboard

Give it the MCP server name, the list of tabs and sections, and its own demo file. Declare the
capabilities after the first publish: `mcp` with the server and its tools, `sample` for the chat
and `desktop` if it uses notifications or the menu bar.
