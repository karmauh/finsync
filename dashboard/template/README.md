# Dashboard template

A shared layout for dashboards published as Claude artifacts that read a local MCP server.
Every dashboard built on it has the same header, tab row, sections, charts and chat panel.

## Files

- `shell.css`: layout, light and dark theme (`light-dark()` and `data-theme`), tiles, bar rows,
  line chart, tables (`.stack` cards on phones, `.scroll` for wide numeric tables), slide-out chat panel.
- `shell.js`: defines `window.Shell`.

## Page skeleton

```html
<link rel="stylesheet" href="template/shell.css">
<header class="top"><span class="brand">name</span><span id="source" class="badge"></span></header>
<nav class="tabs" aria-label="Sections"></nav>
<div class="frame">
  <main><section id="view-overview" class="view">…</section></main>
</div>
<aside id="chat" class="chat" hidden></aside>
<script src="template/shell.js"></script>
```

Each tab `{id, label}` needs a `<section id="view-<id>" class="view">`. Tab ids use ASCII letters,
digits and hyphens and avoid names claude.ai reserves (`settings`, `sidebar`, `customize`,
`upgrade`, `downloads`, `comment-*`).

## Data source

`await Shell.connect({server, probe: {tool, input}, demo: "demo-data.json"})` returns a source:

- **live** when `claude.use("mcp")` resolves and the probe call succeeds within 30 seconds, which leaves
  time to answer a permission prompt;
- **demo** otherwise, read from the demo file: `{"generated_at": "...", "calls": [{"tool", "input", "result"}]}`.
  A call matches on the tool name and the exact input. A missing call rejects with the code `no_demo`.

The source has the same methods in both modes:

| Method | Use |
| --- | --- |
| `watch(tool, input, handler)` | display data; `handler(payload, error)`, and an exception thrown by the handler comes back as `handler(null, error)` |
| `read(tool, input)` | one read, shared with watches of the same call |
| `act(tool, input)` | an action that clears the cache; always rejects in demo mode |
| `unwatchAll()` | before re-registering watches, for example on a month change |
| `refresh()` | drops pending watches and the cache, so the next watches read again |
| `mode`, `today` | `"live"` or `"demo"`; the reference date (the demo file's date in demo mode) |

In live mode calls go through one queue, 400 ms apart, because the host limits how often a page
may call tools. A call rejected for the rate limit is retried after 2, 4, 8 and 16 seconds. Results
are cached by tool and input until `act` or `refresh`. `unwatchAll` and `refresh` start a new
generation: queued calls of an older generation are skipped, and their handlers are not called.

## Helpers

- `Shell.el(tag, attrs, children)`: builds elements; text goes in through `textContent`.
- `Shell.state(target, "loading" | "error" | "empty", message, {retry, height})`: `loading` shows a
  skeleton, `height` keeps the layout from jumping, and `retry` adds a button labelled `Shell.texts.retry`.
- `Shell.tiles(target, [{label, value, note, tone}])`.
- `Shell.bars(target, [{label, value, text, mark, over}])`: HTML rows with percentage widths.
- `Shell.line(target, {labels, series: [{name, color, values, width}], format})`: SVG redrawn by `ResizeObserver`.
- `Shell.table(target, columns, rows, {stack, empty})`: columns are `{label, value(row), num, wrap, tone(row)}`;
  `wrap` lets long text break inside the cell.
- `Shell.router(tabs, onShow)`: hash routing.
- `Shell.chat(panel, {intro, instructions, tools, labels, remember})`: chat through the `sample`
  capability, with `tools` as page functions, in a panel that slides in from the right after a click
  on a floating button; Escape closes it. Enter sends, Shift+Enter adds a line. Answers render
  `**bold**`, `` `code` ``, headings and lists as elements, never as HTML. The instructions are added
  to the first question of each request and are not saved. After a failed answer the question goes
  back into the input. Calling it again replaces the previous panel and button.
  - `remember: true` saves each chat (title, time, up to 60 messages) to the viewer's private
    `data/users/<id>` collection of the `db` capability, so it needs `db` and `user` declared;
    "History" lists the last 30 chats to reopen or delete. Without them chats live only in the page.
  - `labels` overrides the English texts: `title`, `open`, `close`, `placeholder`, `question`, `ask`,
    `thinking`, `limited`, `failed`, `unavailable`, `newChat`, `history`, `back`, `empty`,
    `noHistory`, `remove`, `untitled`, `saveFailed`, `loading`.
- `Shell.use(name)`: `claude.use` with a 10 second limit, `null` outside Claude.
- `Shell.isCancelled(error)`: true when the person declined a tool call.
- `Shell.describe(error)`: a short text for an error, with its code.
- `Shell.texts`: shared English texts (`retry`); a page in another language overrides them.

## A new dashboard

Give it the MCP server name, the list of tabs and sections, and its own demo file. Declare the
capabilities after the first publish: `mcp` with the server and its tools, `sample` for the chat,
`db` and `user` for saved chats, and `desktop` if it uses notifications or the menu bar.
