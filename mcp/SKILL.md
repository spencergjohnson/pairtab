---
name: pairtab
description: >-
  Browse, research and record network traffic with the Pairtab MCP. Use when
  opening Agent browser profiles or reading pages through pairtab tools
  (profiles, open, look, goto, click, hover, drag, mouse, viewport, scroll,
  screenshot, press, type, fill, load, close),
  and for searching and exporting the network traffic every session records
  (record_save, record_search, record_read, record_pages, record_page,
  record_export, record_list).
---

# Pairtab

The MCP holds one browser lease and heartbeats it. Remember a **profile name**
only; never track `lease_id` or `browser_id`.

## Loop

1. `profiles`: Agent names and busy/free. `open` is the bound name or null.
2. `open("your-agent-name")`, or `open()` to resume the last name.
3. `goto(url)`, then `look`: `{url, title, text, page, links[], elements[]}`.
   `look` also returns `text_len`, `content_len` and `resources[]` (fetch/XHR
   URLs). `content_len` much larger than `text_len` means the text you want is
   hidden in the DOM.
   `elements[]` shows up to 100 rows (text inputs and search boxes first, then
   buttons, then other controls and links); `links[]` shows up to 50.
   `elements_total` / `links_total` give the full counts. If
   `elements_truncated` or `links_truncated` is true, get the rest with
   `look(element_offset=next_element_offset)` or
   `look(link_offset=next_link_offset)`. `n` counts across all pages.
4. Act by index: `click(n=…)` / `type(n=…)` / `fill(n=…)` from `elements[]`
   instead of inventing a selector. Indices refresh on every `look`; re-`look`
   after navigating. Replies are `{ok, url, title, changed, after}`.
   `click` also takes `text="Sign in"` (visible text) or `x, y` (CSS viewport
   pixels; see Aiming). Its reply has `target` (what it aimed at) and `hit`
   (what was under the pointer); if `hit` isn't what you meant, something
   covered it. `elements[]` rows carry `box: [x, y, w, h]` in the same pixels.
5. All input is a real, human-paced mouse and keyboard: curved pointer moves,
   wheel scrolling, press-and-hold clicks, typed keys. It reaches inside
   iframes, including cross-origin ones (captchas, payment, SSO): pass
   `frame=` as the iframe's CSS selector or part of its src, e.g.
   `click(frame="hcaptcha", selector="#checkbox")`. `hover(…)` moves without
   clicking. `press("Tab")`, `press("Shift+Tab")`, `press("Enter")`,
   `press("Control+a")` act on whatever has focus.
   `scroll("down"|"up"|"top"|"bottom")` or `scroll(px=±N)` wheels the page.
6. Open a result with `goto(n=…)` from `links[]`. Never build a URL from a
   title.
7. `page`: `ok` | `maybe` | `challenge` | `missing`. `unjam` only on
   `challenge`. On `maybe`, read `text` and continue. `missing` means a bad URL.
   When the text doesn't explain the screen, call `screenshot()`.
8. `wait_for(text=… / selector=…)` for lazy-loaded content.
9. `eval(js, offset=0)`; if `truncated`, call again with the next `offset`.
   `eval` awaits promises (30s cap).
10. `close()` when done.

## Aiming, dragging and the raw mouse

- `screenshot()` returns the image plus `{scale, image_width, css_width,
  device_pixel_ratio, scroll_y, elements, frames, …}`. The viewport image
  draws `elements[]` boxes numbered with the same `n` as `look` (blue) and
  iframes `f1…` (magenta). Pointer x,y = image px / `scale`
  (`scale` is 1.0 unless the viewport is wider than 1440 px).
  `screenshot(grid=100)` adds a labelled coordinate grid.
- `viewport()`: viewport size, device pixel ratio, scroll offsets, page and
  screen size, the pointer position and held buttons.
- `drag(…)`: grab `n` / `selector` / `text` (+`frame`) or `x,y`; drop at
  `to_x,to_y`, by `dx,dy`, or on `to_selector`/`to_text`. Element grabs aim
  at the exact centre. Check `hit` is the handle you meant.
- `mouse("move"|"down"|"up"|"position", x, y)` for anything else; a manual
  drag is `down`, `move` (repeat), `up`.
- `speed`: `fast` | `normal` | `careful` | `human`. `human` (default for drag
  and mouse) draws a fresh pace per action; drags carry slower than moves.

`load(url)` returns `{url, status, headers, body, requests[]}` (Document,
XHR and Fetch). `request(n)` reads one of those rows in full.

## Recording

Every session is recorded from `open` to `close`; there is nothing to start.

1. Browse as usual.
2. `record_search(q)` saves the live recording and searches it. Then
   `record_read(n)`. It shows the response body, or the request body when
   that is where `q` matched; `side="request"|"response"` picks one.
   Binary bodies come back base64 (`encoding`). Long bodies are windowed:
   page with `offset`. Search covers the network traffic.
   To see what a page looked like: `record_pages()` lists every page
   visited with its layers, then `record_page(n, layer=…)`:
   `screenshot` (viewport image) or `full` (whole-page image). Page captures run
   in the background, so a layer can appear a little later.
3. `record_save()` returns a `recording_id` to keep for later. Recording
   continues. Copy ids exactly; they are 8 hex characters.
4. `close()` returns the final `recording_id`.
5. Later: `record_list` (`profile=all` for every Agent profile) and
   `record_search(q, recording_id=…)`.
6. `record_export()` writes the whole recording as a `.har` file (opens in
   Chrome DevTools, Charles, Proxyman) and returns its path. Nothing is
   redacted.

If Chrome dies or is replaced mid-session, the next reply carries a `notice`.
Recording restarts on its own, but pages and traffic from before the restart
are gone, so redo the steps you need captured.

## Setup

The MCP talks to the Pairtab API at `PAIRTAB_URL` (default `http://127.0.0.1:9100`,
the local stack from `./build_and_run.sh`). To point Claude Code at another
Pairtab, re-run `pairtab/mcp/install.sh --url https://your-pairtab-host [--token …]`
and restart Claude Code. If every tool fails with a connection error, the stack
is not running at that URL.
