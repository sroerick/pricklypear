#!/usr/bin/env python3
"""Generate packages/pp_docs/pp_docs.tuna from real booted .tuna sources + curated docs.

Produces a 100% pure-Tuna (caps []) Smalltalk Browser & Agent Docs registry that
both pp_os_runtime (/browser, /api/browser) and pp_os_horse_worker (docs_read,
image_browse) import directly from the verified CAS image.
"""

from __future__ import annotations

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TUNA_NATIVE = os.environ.get("TUNA_NATIVE", "/home/roerick/repomaxx/tuna-native")
TPACK_REPOS = os.environ.get("TPACK_REPOS", "/home/roerick/repomaxx/tpack-repos")
OUT_PATH = os.path.join(ROOT, "packages", "pp_docs", "pp_docs.tuna")

# Ordered list of (pkg_name, summary, path, all_top_defs_exported)
PKG_SOURCES = [
    (
        "core/std",
        "Core standard library: lists, options, results, KV maps, bytes, hashing, sorting",
        os.path.join(TUNA_NATIVE, "packages", "core_std", "std.tuna"),
        True,
    ),
    (
        "core/bytes",
        "Binary helpers: byte construction, big/little-endian integers, VLQ, cursors, hex, Base64",
        os.path.join(TUNA_NATIVE, "packages", "core_bytes", "bytes.tuna"),
        False,
    ),
    (
        "core/json",
        "Pure-Tuna JSON parser, constructors (jobj/jstr/jint/jarr), getters, and encoder",
        os.path.join(TUNA_NATIVE, "packages", "core_json", "json.tuna"),
        False,
    ),
    (
        "pkg/tcvm_pp_notes",
        "Roam-style CAS knowledge graph: documents, rose-tree outline nodes, tags, states",
        os.path.join(TPACK_REPOS, "tcvm-pp-notes", "packages", "tcvm_pp_notes", "tcvm_pp_notes.tuna"),
        False,
    ),
    (
        "pkg/tcvm_horse_thread",
        "CAS-backed Horse agent threads, pending queues, traces, LLM config & policy",
        os.path.join(TPACK_REPOS, "tcvm-horse", "packages", "tcvm_horse_thread", "horse_thread.tuna"),
        False,
    ),
    (
        "pkg/pp_bugs",
        "CAS-native feedback & bug tracker (FB-#### tickets, verdicts, severities, blobs)",
        os.path.join(ROOT, "packages", "pp_bugs", "pp_bugs.tuna"),
        False,
    ),
    (
        "pkg/pp_factory",
        "CAS-native software factory: Horse lane scheduler, in-image source mirror, candidates & checkpoints",
        os.path.join(ROOT, "packages", "pp_factory", "pp_factory.tuna"),
        False,
    ),
    (
        "pkg/pp_drive",
        "CAS-backed user Drive filesystem: folders, blobs, history, rewind, 3-way merge",
        os.path.join(ROOT, "packages", "pp_drive", "pp_drive.tuna"),
        False,
    ),
    (
        "pkg/pp_cas_sync",
        "TPK3 Merkle DAG export/import and content-addressed ref extraction",
        os.path.join(ROOT, "packages", "pp_cas_sync", "pp_cas_sync.tuna"),
        False,
    ),
    (
        "pkg/pp_os_horse_worker",
        "Capability-separated Horse tool executor & worker CAS coordination",
        os.path.join(ROOT, "packages", "pp_os_horse_worker", "pp_os_horse_worker.tuna"),
        False,
    ),
    (
        "pkg/pp_os_runtime",
        "Pricklypear OS HTTP runtime, Filmstrip shell, live TEA router, REPL & Horse UI",
        os.path.join(ROOT, "packages", "pp_os_runtime", "pp_os_runtime.tuna"),
        False,
    ),
    (
        "pkg/pp_app_inspector",
        "Example dynamic .tpack plugin app mounted via image.resolve at /apps/inspector",
        os.path.join(ROOT, "packages", "pp_app_inspector", "pp_app_inspector.tuna"),
        False,
    ),
]

MAX_SRC_BYTES = 520

CURATED_DOCS: list[tuple[str, str, str, str]] = [
    (
        "index",
        "Pricklypear OS Docs Index",
        "Overview of all built-in reference guides and how to browse live image definitions",
        """PRICKLYPEAR OS — LIVE DOCUMENTATION & SMALLTALK BROWSER

Available doc topics (call docs_read with topic, or browse /browser):
  - tuna        Tuna ML language syntax, data types, pattern matching, and gotchas
  - tea         Declarative TEA micro-apps (<app>_init, <app>_update, <app>_view)
  - primitives  Built-in tcvm primitives (bytes.*, int.*, tree.*, store.*, image.*, tuna.compile)
  - cas         User-scoped CAS roots, branches, and Law-2 capability isolation
  - tools       Guide to Horse OS tools (notes, live apps, Filmstrip, browser, feedback)

Use image_browse to explore live packages and inspect exact Tuna source code:
  - image_browse()                          List all packages & doc topics
  - image_browse(package="core/std")        List exported functions & signatures in a package
  - image_browse(query="split")             Search docs, packages, functions, and your live apps
  - image_browse(def="bytes_split")         Read the exact Tuna source, signature & Merkle hash of a def
  - image_browse(def="counter")             Inspect the full Tuna source of your own /live/<user>/counter app""",
    ),
    (
        "tuna",
        "Tuna ML Language & Syntax Guide",
        "Exact Tuna ML syntax: values, records, lists, match, recursion, and common mistakes",
        """TUNA ML QUICK REFERENCE (live in-VM compiler)

VALUES & LITERALS:
  - Unit / empty / nil:   <>
  - Booleans:             true, false   (false == <>, true == <<>>)
  - 64-bit ints:          0, 42, -7     (+, -, *, /, %, ==, !=, <, <=, >, >=)
  - Strings (bytes):      "hello\\n"    concatenation is `++` (NEVER `^` or `+`!)
  - Binary trees:         <> (Leaf), <a> (Stem), <a, b> (Fork)
  - Labeled rose trees:   <"ok" | val>, <"none" |>, <"err" | msg>
                          (Note: 0-child rose tree MUST end with `|>`, e.g. <"none" |>!)
  - Lists (semicolons!):  [], [1; 2; 3], h :: t
  - Records (semicolons): { count = 0; hist = [] }   field access: st.count

BINDINGS & FUNCTIONS:
  export def add a b = a + b
  def helper x = let y = x * 2 in y + 1
  let f = fn x -> x + 1 in f 5
  let rec sum xs acc =
    match xs with
    | [] -> acc
    | h :: t -> sum t (acc + h)
  in sum [1; 2; 3] 0

BRANCHING & PATTERN MATCHING:
  - `if cond then a else b` works in expressions and function bodies.
  - `match expr with | pat -> body | _ -> fallback` (supports `when` guards):
      match msg.act with
      | "inc" -> n + 1
      | "dec" -> n - 1
      | _ -> n
  - List matching:
      match xs with
      | [] -> "empty"
      | h :: t -> h
  - Rose-tree matching:
      match res with
      | <"ok" | v> -> v
      | <"err" | e> -> e
      | _ -> ""
  - Pipe operator:  x |> f |> g

COMMON MISTAKES TO AVOID:
  1. Do NOT use `^` for string concat — use `++`.
  2. Do NOT use `=` for equality or `<>` for inequality — use `==` and `!=` (`<>` is unit/Leaf!).
  3. Separate list and record elements with semicolons `;`, NOT commas `,`.
  4. Inside `<"tag" | a, b>` angle brackets, wrap expressions containing `>` (like `if n > 5 ...`) in parens or bind with `let` first.
  5. `tuna_eval` and `tuna_compile` automatically bind read-only `core/std`, `core/json`, and `pp_os_html_esc` helpers (e.g. `bytes_to_int`, `int_to_bytes`, `bytes_trim`, `bytes_split`, `bytes_join`, `bytes_replace`, `list_map`, `list_filter`, `list_rev`, `pp_os_html_esc`, `json_parse`, `json_encode`) with NO `import` needed (leading `import ...` headers are also accepted and stripped).""",
    ),
    (
        "tea",
        "Declarative TEA Micro-Apps (/live/<user>/<app>)",
        "Build zero-boilerplate persistent web apps with _init, _update, and _view",
        """DECLARATIVE TEA LIVE APPS IN PRICKLYPEAR OS

Define three exports in one tuna_compile call:
  1. export def <app>_init = <initial_state>
  2. export def <app>_update state msg = <next_state>
  3. export def <app>_view state = "<html ...>"

WHAT THE RUNTIME DOES FOR YOU AUTOMATICALLY:
  - Routes GET & POST at /live/<user>/<app>
  - Loads & atomically CAS-saves state at data/u/<user>/app/<app>
  - Auto-injects route-scoped CSRF hidden tokens into every <form method="post">
  - Auto-binds read-only `core/std` (`int_to_bytes`, `bytes_to_int`, `bytes_trim`, `bytes_split`, `bytes_join`, `list_map`, `list_filter`, etc.), `core/json`, and `pp_os_html_esc` — no `import` or manual decimal parsers needed!
  - Wraps your HTML fragment in Pricklypear's native dark/light theme (.card, buttons, inputs, tables)
  - Automatically tombstones any old raw `<app>` handler when `<app>_view` is compiled!

SHAPE OF `msg` PASSED TO `<app>_update state msg`:
  { act = <form field "act">; val = <form field "val">; body = <raw body>; query = <query>; user = "<user>" }

EXAMPLE — COUNTER WITH HISTORY (records + lists + recursion):
  export def counter_init = { count = 0; hist = [] }

  export def counter_update st msg =
    match msg.act with
    | "inc" -> { count = st.count + 1; hist = ("+1 -> " ++ prim("int.to_bytes", st.count + 1)) :: st.hist }
    | "dec" -> { count = st.count - 1; hist = ("-1 -> " ++ prim("int.to_bytes", st.count - 1)) :: st.hist }
    | "reset" -> { count = 0; hist = "reset -> 0" :: st.hist }
    | _ -> st

  export def counter_view st =
    let rec render_hist xs n acc =
      if n <= 0 then acc
      else match xs with
      | [] -> acc
      | h :: t -> render_hist t (n - 1) (acc ++ "<li>" ++ h ++ "</li>")
    in
    let hist_html =
      match st.hist with
      | [] -> "<p class=\\"muted\\">No actions yet.</p>"
      | _ -> "<ul>" ++ render_hist st.hist 10 "" ++ "</ul>"
    in
    "<div class=\\"card\\"><h1>Counter: " ++ prim("int.to_bytes", st.count) ++ "</h1>"
    ++ "<form method=\\"post\\">"
    ++ "<button name=\\"act\\" value=\\"dec\\" class=\\"secondary\\">-1</button> "
    ++ "<button name=\\"act\\" value=\\"inc\\">+1</button> "
    ++ "<button name=\\"act\\" value=\\"reset\\" class=\\"secondary\\">Reset</button>"
    ++ "</form><h3>History</h3>" ++ hist_html ++ "</div>"

WORKFLOW:
  1. tuna_compile(src=...)
  2. live_test(def="counter", method="GET") and live_test(def="counter", method="POST", act="inc")
  3. app_install(slug="counter", name="Counter", url="/live/<user>/counter", subtitle="Counter with history")""",
    ),
    (
        "primitives",
        "TCVM Built-in Primitives",
        "Reference for prim(...) calls available directly inside Tuna expressions & live apps",
        """TCVM BUILT-IN PRIMITIVES (no imports required)

BYTES / STRINGS:
  prim("bytes.len", s)                 -> int byte length
  prim("bytes.at", s, i)               -> int byte value (0..255) at index i
  prim("bytes.slice", s, off, len)     -> byte substring
  prim("bytes.concat", a, b)           -> concatenated bytes (same as a ++ b)
  prim("bytes.find", hay, needle)      -> int index or -1 if not found
  prim("bytes.sha256", s)              -> 64-char lowercase hex SHA-256 string

INTEGERS:
  prim("int.to_bytes", n)              -> decimal ASCII string (e.g. 42 -> "42")
  prim("bytes.to_int", s)              -> <true, n> on valid decimal integer, or <> on invalid input
    (Prefer auto-bound `bytes_to_int s` from core/std, which returns `<"some" | n>` or `<"none" |>`)

AUTO-BOUND STDLIB HELPERS (available directly in tuna_eval & tuna_compile, no `import` needed):
  bytes_to_int, int_to_bytes, bytes_trim, bytes_split, bytes_join, bytes_replace,
  bytes_contains, bytes_starts_with, bytes_len, bytes_slice, bytes_slice_from,
  ascii_lower, list_map, list_filter, list_len, list_rev, list_append, list_mem,
  kv_get, kv_set, kv_del, pp_os_html_esc, json_parse, json_encode, jobj, jstr, jint, jget_str

TREES & CAS STORE (sandboxed to user roots in live apps!):
  prim("tree.hash", v)                 -> 64-char hex Merkle hash of any value/function
  prim("store.get_root", root_name)    -> <true, hash> or <>
  prim("store.get", hash)              -> <true, value> or <>
  prim("store.put", value)             -> hash
  prim("store.cas_root", root, expected, next_hash) -> true or false
    (expected is <> for new root or <true, prev_hash> for update)

IMAGE INTROSPECTION:
  prim("image.defs", <>)               -> list of exported def names in live VM image
  prim("image.resolve", name)          -> <true, fn_val> or <>""",
    ),
    (
        "cas",
        "CAS Roots, Branches & Law-2 Isolation",
        "User-scoped CAS namespace layout and capability boundaries",
        """PRICKLYPEAR CAS NAMESPACE & CAPABILITY MODEL

USER-SCOPED CAS ROOTS (readable/writable by user <u_name> in sandbox):
  - data/u/<user>/...           User app data (TEA apps store state at data/u/<user>/app/<app>)
  - data.u.<user>.notes.*       Roam note documents & outlines
  - live/<user>/index           Index of compiled live defs for <user>
  - live/<user>/def/<name>      Compiled live_def (<"live_def" | name, src, fn_val>) or <"deleted" |>
  - branch/<user>/personal      Personal Filmstrip menu & app overrides (child of system/main)
  - erde/u/<user>/*             Horse sessions, threads, meta (read-only from sandbox!)

LAW-2 CAPABILITY ISOLATION:
  - The public web server (`tcvm serve --authority data`) holds NO LLM API keys and NO outbound HTTP.
  - User API keys are sealed in CAS using X25519 + ChaCha20-Poly1305 (`vault/u/<user>/slot/*`).
  - Only the isolated worker (`pricklypear-worker`) holds the vault private key, and tool calls
    run in a fresh `tcvm call --authority worker` sandbox with an EMPTY vault environment.
  - Cross-user roots (`data/u/<other>/...`), `vault/*`, `os/identities`, and `branch/system/*`
    are strictly capability-denied inside live apps and Horse tools.""",
    ),
    (
        "tools",
        "Horse Agent Tools Reference",
        "How to use Horse's OS, Notes, Live App, Browser, and Feedback tools effectively",
        """HORSE AGENT TOOLS GUIDE

EXPLORATION & DOCS (read first instead of guessing!):
  - docs_read(topic)             Read built-in docs: index, tuna, tea, primitives, cas, tools
  - image_browse(def|package|query)  Smalltalk browser: list packages, search defs, or inspect exact Tuna source
  - live_list()                  List all compiled /live/<user>/* apps and preview their source
  - cas_get(root)                Read a user-scoped CAS root (always pass full path e.g. data/u/<user>/...)
  - tuna_eval(expr)              Test a small Tuna expression (returns readable lists, trees, and compiler errors)

BUILDING & MANAGING LIVE APPS:
  - tuna_compile(src)            Compile Tuna program -> mounts /live/<user>/<app> (auto-clears raw/TEA conflicts)
  - live_test(def, method, act, val, ...)  Verify GET and POST execution in sandbox
  - app_install(slug, name, url, subtitle) Mount onto Left OS Rail + Command Palette and open in Filmstrip
  - open_pane(url, slug, name)   Open or reload a live app or /notes/<doc_id> side-by-side in Filmstrip
  - live_delete(def)             Delete & tombstone a live app (raw + TEA defs) and unmount from menu
  - app_uninstall(slug)          Remove an app from the personal menu without deleting its compiled code

NOTES & FEEDBACK:
  - notes_list(), notes_read(doc_id), notes_write(doc_id, title, ...)
  - file_feedback(title, notes, app, verdict, severity, route)  Log an OS bug/papercut to /feedback""",
    ),
]


def tuna_escape(s: str) -> str:
    return (
        s.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )


def extract_defs(path: str, all_top: bool) -> list[tuple[str, str, str]]:
    """Extract (name, signature, truncated_source) for exported defs in a .tuna file."""
    if not os.path.isfile(path):
        print(f"WARNING: missing source {path}", file=sys.stderr)
        return []
    lines = open(path, "r", encoding="utf-8").read().splitlines()
    pat = re.compile(
        r"^(?:export\s+)?def\s+(?:rec\s+)?([a-zA-Z0-9_]+)\b(.*)$"
        if all_top
        else r"^export\s+def\s+(?:rec\s+)?([a-zA-Z0-9_]+)\b(.*)$"
    )
    top_pat = re.compile(r"^(?:export\s+def|def|spec|import|type)\b")
    results: list[tuple[str, str, str]] = []
    i = 0
    n = len(lines)
    while i < n:
        m = pat.match(lines[i])
        if not m:
            i += 1
            continue
        name = m.group(1)
        if name.startswith("pp_os_vault_"):
            i += 1
            continue
        sig_line = lines[i].strip()
        if sig_line.endswith("="):
            sig = sig_line[:-1].strip()
        else:
            eq_idx = sig_line.find("=")
            sig = sig_line[:eq_idx].strip() if eq_idx > 0 else sig_line
        # Collect body until next top-level declaration or blank-separated top block
        body_lines = [lines[i]]
        j = i + 1
        while j < n:
            ln = lines[j]
            if top_pat.match(ln):
                break
            body_lines.append(ln)
            if len(body_lines) >= 26:
                body_lines.append("  -- ...")
                break
            j += 1
        while body_lines and body_lines[-1].strip() == "":
            body_lines.pop()
        src = "\n".join(body_lines)
        if len(src.encode("utf-8")) > MAX_SRC_BYTES:
            src = src.encode("utf-8")[:MAX_SRC_BYTES].decode("utf-8", errors="ignore").rstrip() + "\n  -- ...(truncated)"
        results.append((name, sig, src))
        i = j
    return results


def main() -> int:
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    pkg_blocks: list[tuple[str, str, list[tuple[str, str, str]]]] = []
    total_defs = 0
    for pkg_name, summary, path, all_top in PKG_SOURCES:
        defs = extract_defs(path, all_top)
        total_defs += len(defs)
        pkg_blocks.append((pkg_name, summary, defs))

    out: list[str] = [
        "-- pkg/pp_docs: Auto-generated Smalltalk Browser & Agent Docs Registry (caps []).",
        "-- Generated by scripts/gen_pp_docs.py from real booted .tuna package sources.",
        "",
        'import "core/std" [',
        "  list_len, list_rev, list_map, list_filter, list_take,",
        "  bytes_len, bytes_trim, bytes_contains, bytes_join, ascii_lower, int_to_bytes",
        "]",
        "",
        "export def pp_docs_topics =",
        "  [",
    ]
    for idx, (slug, title, summary, _body) in enumerate(CURATED_DOCS):
        sep = ";" if idx + 1 < len(CURATED_DOCS) else ""
        out.append(
            f'    <"doc_meta" | "{tuna_escape(slug)}", "{tuna_escape(title)}", "{tuna_escape(summary)}">{sep}'
        )
    out.append("  ]")
    out.append("")
    out.append("export def pp_docs_get slug =")
    out.append("  match ascii_lower (bytes_trim slug) with")
    for slug, title, _summary, body in CURATED_DOCS:
        out.append(
            f'  | "{tuna_escape(slug)}" -> <"some" | "{tuna_escape(slug)}", "{tuna_escape(title)}", "{tuna_escape(body)}">'
        )
    out.append('  | _ -> <"none" |>')
    out.append("")

    # Package summaries
    out.append("export def pp_docs_packages =")
    out.append("  [")
    for idx, (pkg_name, summary, defs) in enumerate(pkg_blocks):
        sep = ";" if idx + 1 < len(pkg_blocks) else ""
        out.append(
            f'    <"pkg_meta" | "{tuna_escape(pkg_name)}", "{tuna_escape(summary)}", {len(defs)}>{sep}'
        )
    out.append("  ]")
    out.append("")

    # Per-package def lists (kept in separate defs to keep functions small and fast to compile!)
    pkg_fn_names: list[tuple[str, str]] = []
    for pkg_name, _summary, defs in pkg_blocks:
        fn_slug = re.sub(r"[^a-z0-9_]", "_", pkg_name.lower())
        fn_name = f"pp_docs_defs_{fn_slug}"
        pkg_fn_names.append((pkg_name, fn_name))
        out.append(f"def {fn_name} =")
        out.append("  [")
        for idx, (dname, sig, src) in enumerate(defs):
            sep = ";" if idx + 1 < len(defs) else ""
            out.append(
                f'    <"def_doc" | "{tuna_escape(pkg_name)}", "{tuna_escape(dname)}", "{tuna_escape(sig)}", "{tuna_escape(src)}">{sep}'
            )
        out.append("  ]")
        out.append("")

    out.append("export def pp_docs_pkg_defs pkg =")
    out.append("  match ascii_lower (bytes_trim pkg) with")
    for pkg_name, fn_name in pkg_fn_names:
        out.append(f'  | "{tuna_escape(pkg_name.lower())}" -> {fn_name}')
    out.append("  | _ -> []")
    out.append("")

    out.append("def pp_docs_all_pkg_lists =")
    out.append("  [")
    for idx, (_pkg_name, fn_name) in enumerate(pkg_fn_names):
        sep = ";" if idx + 1 < len(pkg_fn_names) else ""
        out.append(f"    {fn_name}{sep}")
    out.append("  ]")
    out.append("")

    out.append(
        """export def pp_docs_lookup def_name =
  let target = bytes_trim def_name in
  let rec find_in xs =
    match xs with
    | [] -> <"none" |>
    | <"def_doc" | p, n, sg, sr> :: rest ->
        if n == target then <"some" | p, n, sg, sr>
        else find_in rest
    | _ :: rest -> find_in rest
  in
  let rec find_pkgs ps =
    match ps with
    | [] -> <"none" |>
    | xs :: rest ->
        (match find_in xs with
         | <"some" | p, n, sg, sr> -> <"some" | p, n, sg, sr>
         | _ -> find_pkgs rest)
  in
  if target == "" then <"none" |> else find_pkgs pp_docs_all_pkg_lists

export def pp_docs_search query limit =
  let q = ascii_lower (bytes_trim query) in
  let lim = if limit <= 0 then 30 else limit in
  let rec scan_docs ds n acc =
    if n >= lim then <n, acc>
    else match ds with
    | [] -> <n, acc>
    | <"doc_meta" | slug, title, summ> :: rest ->
        let hit = q == "" || bytes_contains (ascii_lower slug) q || bytes_contains (ascii_lower title) q || bytes_contains (ascii_lower summ) q in
        if hit then scan_docs rest (n + 1) (<"hit" | "doc", "docs", slug, title ++ " — " ++ summ> :: acc)
        else scan_docs rest n acc
    | _ :: rest -> scan_docs rest n acc
  in
  let rec scan_defs xs n acc =
    if n >= lim then <n, acc>
    else match xs with
    | [] -> <n, acc>
    | <"def_doc" | p, nm, sg, _sr> :: rest ->
        let hit = q == "" || bytes_contains (ascii_lower nm) q || bytes_contains (ascii_lower sg) q || bytes_contains (ascii_lower p) q in
        if hit then scan_defs rest (n + 1) (<"hit" | "def", p, nm, sg> :: acc)
        else scan_defs rest n acc
    | _ :: rest -> scan_defs rest n acc
  in
  let rec scan_pkgs ps n acc =
    if n >= lim then list_rev acc
    else match ps with
    | [] -> list_rev acc
    | xs :: rest ->
        let <n2, acc2> = scan_defs xs n acc in
        scan_pkgs rest n2 acc2
  in
  let <n1, acc1> = scan_docs pp_docs_topics 0 [] in
  scan_pkgs pp_docs_all_pkg_lists n1 acc1

spec pp_docs_lookup
  "Indexes built-in doc guides and real exported Tuna definitions across core and Pricklypear packages."
  status implemented
  caps []
  accept "loads curated doc topics and looks up core/std functions cleanly" =
    list_len pp_docs_topics >= 6
    && (match pp_docs_get "tuna" with | <"some" | "tuna", _, body> -> bytes_len body > 100 | _ -> false)
    && (match pp_docs_get "tea" with | <"some" | "tea", _, body> -> bytes_len body > 100 | _ -> false)
    && (match pp_docs_lookup "list_map" with | <"some" | "core/std", "list_map", _, _> -> true | _ -> false)
    && list_len (pp_docs_search "bytes" 10) > 0
"""
    )

    content = "\n".join(out)
    with open(OUT_PATH, "w", encoding="utf-8") as fp:
        fp.write(content)
    print(f"Generated {OUT_PATH}: {len(pkg_blocks)} packages, {total_defs} defs, {len(CURATED_DOCS)} docs ({len(content)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
