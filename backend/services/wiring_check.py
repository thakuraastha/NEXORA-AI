"""Static check that the generated browser UI calls only routes the generated FastAPI app defines.

Nothing is executed and this is not a JavaScript parser: a small scanner that respects strings, template
literals and comments finds

- ``fetch(url, options)`` calls, including calls through a one-level wrapper such as
  ``function api(path, options) { return fetch("/api" + path, options) }``;
- ``XMLHttpRequest`` ``.open("METHOD", url)`` calls;
- ``<form action=... method=...>`` in the HTML pages.

URLs are resolved from string literals, template literals and ``+`` concatenation with string constants
declared in the same file. Any other part (``${id}``, ``encodeURIComponent(id)``, a variable) is a dynamic
segment, and a dynamic segment only matches a path parameter (``{item_id}``) of a route, never a literal
segment: the checker cannot know its value, so it does not assume one.

Findings:
- error: a resolved call with no route of that method and path pattern (or an external URL);
- warning: a call whose URL or method cannot be resolved statically (it is reported, not assumed to work);
- info: a backend route the UI never calls.
"""

import re
from html.parser import HTMLParser

METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
DYNAMIC = "\x00"
PAIRS = {"(": ")", "[": "]", "{": "}"}
IDENTIFIER = re.compile(r"[A-Za-z_$][\w$]*")
# Platform scaffolding that a UI is not expected to call.
SCAFFOLD = {"GET /", "GET /health", "GET /metrics", "GET /assets"}


def _skip_string(text, i):
    """Index just past the string/template literal starting at text[i]."""
    quote = text[i]
    i += 1
    while i < len(text):
        char = text[i]
        if char == "\\":
            i += 2
            continue
        if char == quote:
            return i + 1
        if quote == "`" and text.startswith("${", i):
            i = _close(text, i + 1) + 1
            continue
        if char == "\n" and quote != "`":
            return i
        i += 1
    return i


def _close(text, i):
    """Index of the bracket closing the one at text[i] (strings and template literals are skipped)."""
    stack = [PAIRS[text[i]]]
    i += 1
    while i < len(text):
        char = text[i]
        if char in "'\"`":
            i = _skip_string(text, i)
            continue
        if char in PAIRS:
            stack.append(PAIRS[char])
        elif char in ")]}":
            stack.pop()
            if not stack:
                return i
        i += 1
    return len(text) - 1


def strip_comments(source):
    """Blank out // and /* */ comments outside strings, keeping offsets and newlines."""
    out, i = list(source), 0
    while i < len(source):
        char = source[i]
        if char in "'\"`":
            i = _skip_string(source, i)
            continue
        if source.startswith("//", i):
            end = source.find("\n", i)
            end = len(source) if end == -1 else end
            out[i:end] = " " * (end - i)
            i = end
            continue
        if source.startswith("/*", i):
            end = source.find("*/", i + 2)
            end = len(source) if end == -1 else end + 2
            out[i:end] = ["\n" if c == "\n" else " " for c in source[i:end]]
            i = end
            continue
        i += 1
    return "".join(out)


def _split(text, separator):
    """Split at top-level separators (outside brackets and strings)."""
    parts, depth, start, i = [], 0, 0, 0
    while i < len(text):
        char = text[i]
        if char in "'\"`":
            i = _skip_string(text, i)
            continue
        if char in PAIRS:
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif char == separator and depth == 0:
            parts.append(text[start:i])
            start = i + 1
        i += 1
    parts.append(text[start:])
    return [part.strip() for part in parts]


def _string_value(expr):
    """The value of a plain string literal or a template literal without substitutions, else None."""
    expr = expr.strip()
    if len(expr) >= 2 and expr[0] == expr[-1] and expr[0] in "'\"`" and _skip_string(expr, 0) == len(expr):
        body = expr[1:-1]
        if expr[0] == "`" and "${" in body:
            return None
        return re.sub(r"\\(.)", r"\1", body)
    return None


def _unwrap(expr):
    expr = expr.strip()
    while expr.startswith("(") and _close(expr, 0) == len(expr) - 1:
        expr = expr[1:-1].strip()
    return expr


def resolve(expr, env):
    """Resolve a URL expression to text with DYNAMIC markers for unknown parts; None if nothing is literal.

    env maps identifiers to resolved text (which may itself contain DYNAMIC)."""
    expr = _unwrap(expr)
    parts = _split(expr, "+")
    if len(parts) > 1:
        pieces = [resolve(part, env) for part in parts]
        return "".join(DYNAMIC if piece is None else piece for piece in pieces)
    value = _string_value(expr)
    if value is not None:
        return value
    if expr.startswith("`") and _skip_string(expr, 0) == len(expr):
        out, i, body = [], 1, expr
        while i < len(body) - 1:
            if body.startswith("${", i):
                end = _close(body, i + 1)
                inner = resolve(body[i + 2 : end], env)
                out.append(DYNAMIC if inner is None else inner)
                i = end + 1
                continue
            if body[i] == "\\" and i + 1 < len(body) - 1:
                out.append(body[i + 1])
                i += 2
                continue
            out.append(body[i])
            i += 1
        return "".join(out)
    if IDENTIFIER.fullmatch(expr) and expr in env:
        return env[expr]
    return None


def _declarations(source):
    """identifier -> [(offset, expression text)] for const/let/var declarations, in source order."""
    found = {}
    for match in re.finditer(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=(?!=)\s*", source):
        start = match.end()
        end, depth, i = len(source), 0, start
        while i < len(source):
            char = source[i]
            if char in "'\"`":
                i = _skip_string(source, i)
                continue
            if char in PAIRS:
                depth += 1
            elif char in ")]}":
                depth -= 1
                if depth < 0:
                    end = i
                    break
            elif depth == 0 and char in ";,":
                end = i
                break
            elif depth == 0 and char == "\n":
                before, after = source[start:i].rstrip(), source[i:].lstrip()
                # A statement continues over a line break after or before an operator.
                if not (before.endswith(tuple("+-*/,(?:=|&")) or after.startswith(tuple("+.?:"))):
                    end = i
                    break
            i += 1
        found.setdefault(match.group(1), []).append((match.start(), source[start:end].strip()))
    return found


def _environment(declarations, offset):
    """Identifiers resolvable at offset: the nearest earlier declaration whose value resolves to a string."""
    env, objects = {}, {}
    for name, items in declarations.items():
        earlier = [expr for position, expr in items if position < offset]
        if not earlier:
            continue
        expr = earlier[-1]
        if expr.startswith("{"):
            objects[name] = expr
            continue
        value = resolve(expr, {})
        if value is not None:
            env[name] = value
    return env, objects


ABSENT = ""


def _explicit_method(options, objects, bindings, raw):
    """The method an options expression names: ABSENT if it names none, None if it is not statically known."""
    if options is None or not options.strip():
        return ABSENT
    options = _unwrap(options)
    if IDENTIFIER.fullmatch(options):
        if options in raw:
            return _explicit_method(raw[options], objects, {}, {})
        if options in objects:
            return _explicit_method(objects[options], objects, {}, {})
        return None
    if not options.startswith("{"):
        return None
    method = ABSENT
    for entry in _split(options[1:-1], ","):
        if entry.startswith("..."):
            inner = _explicit_method(entry[3:].strip(), objects, bindings, raw)
            if inner is None:
                return None
            method = inner or method
            continue
        key, colon, value = entry.partition(":")
        if key.strip().strip("'\"") != "method":
            continue
        value = value.strip() if colon else "method"  # shorthand { method }
        literal = _string_value(value)
        if literal is None and IDENTIFIER.fullmatch(value) and DYNAMIC not in bindings.get(value, DYNAMIC):
            literal = bindings[value]
        if literal is None or literal.upper() not in METHODS:
            return None
        method = literal.upper()
    return method


def _method(options, objects, bindings, raw):
    """HTTP method of a fetch call (GET when none is named); None when it is not statically known."""
    method = _explicit_method(options, objects, bindings, raw)
    return "GET" if method == ABSENT else method


def _calls(source, pattern):
    """(offset, [argument texts]) for each call matching pattern (which must end at the opening paren)."""
    for match in re.finditer(pattern, source):
        open_at = match.end() - 1
        close_at = _close(source, open_at)
        yield match.start(), _split(source[open_at + 1 : close_at], ",")


def _parameters(text):
    names, defaults = [], {}
    for part in _split(text, ","):
        if not part or part.startswith(("{", "[")):
            names.append(None)
            continue
        name, _, default = part.removeprefix("...").partition("=")
        names.append(name.strip())
        if default.strip():
            defaults[name.strip()] = default.strip()
    return names, defaults


def _functions(source):
    """Named functions: (name, header span, parameter names, defaults, body span)."""
    headers = [
        r"\b(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(",
        r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?(?:function\s*[\w$]*\s*)?\(",
        r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?([A-Za-z_$][\w$]*)\s*=>",
    ]
    found = []
    for number, header in enumerate(headers):
        for match in re.finditer(header, source):
            if number == 2:  # `const api = path => ...`: one parameter, no parentheses
                names, defaults, close_at, rest_at = [match.group(2)], {}, match.end() - 1, match.end()
            else:
                open_at = match.end() - 1
                close_at = _close(source, open_at)
                arrow = re.match(r"\s*=>\s*", source[close_at + 1 :])
                if "function" not in match.group(0) and not arrow:
                    continue  # `const x = (a + b)` is not a function
                names, defaults = _parameters(source[open_at + 1 : close_at])
                rest_at = close_at + 1 + (arrow.end() if arrow else 0)
            body_at = rest_at + len(source[rest_at:]) - len(source[rest_at:].lstrip())
            if body_at < len(source) and source[body_at] == "{":
                body = (body_at, _close(source, body_at))
            else:
                line_end = source.find("\n", body_at)
                body = (body_at, len(source) if line_end == -1 else line_end)
            found.append((match.group(1), (match.start(), close_at), names, defaults, body))
    return found


FETCH = r"(?<![\w$.])(?:(?:window|globalThis|self)\.)?fetch\s*\("


def javascript_calls(path, source):
    """Resolved UI calls in one JavaScript file: dicts with file, line, method, url (None if unresolved)."""
    source = strip_comments(source)
    declarations = _declarations(source)

    def line(offset):
        return source.count("\n", 0, offset) + 1

    wrappers, inside = {}, []
    for name, header, params, defaults, (start, end) in _functions(source):
        for offset, args in _calls(source[start:end], FETCH):
            names = set(re.findall(r"[A-Za-z_$][\w$]*", args[0])) if args else set()
            if names & set(filter(None, params)):
                wrappers[name] = (header, params, defaults, args[0], args[1] if len(args) > 1 else None,
                                  start + offset)
                inside.append(start + offset)
                break
    results = []
    for offset, args in _calls(source, FETCH):
        if offset in inside or not args or not args[0]:
            continue
        env, objects = _environment(declarations, offset)
        url = resolve(args[0], env)
        results.append({"file": path, "line": line(offset), "url": url, "expression": args[0][:120],
                        "method": _method(args[1] if len(args) > 1 else None, objects, env, {})})
    for name, (header, params, defaults, url_expr, options, fetch_at) in wrappers.items():
        calls = [(offset, args) for offset, args in _calls(source, r"(?<![\w$.])" + re.escape(name) + r"\s*\(")
                 if not header[0] <= offset <= header[1]]
        if not calls:
            # Only passed by reference (e.g. an event handler): its arguments are unknown, so are they.
            calls = [(fetch_at, [])]
        for offset, args in calls:
            env, objects = _environment(declarations, offset)
            bindings, raw = dict(env), {}
            for index, param in enumerate(params):
                if param is None:
                    continue
                given = args[index] if index < len(args) and args[index] else defaults.get(param)
                raw[param] = given
                value = resolve(given, env) if given else None
                if value is None and given and IDENTIFIER.fullmatch(given) and given in objects:
                    raw[param] = objects[given]
                bindings[param] = DYNAMIC if value is None else value
            url = resolve(url_expr, bindings)
            if url is not None and url.startswith(DYNAMIC):
                url = None
            results.append({"file": path, "line": line(offset), "url": url,
                            "expression": (args[0] if args else url_expr)[:120],
                            "method": _method(options, objects, bindings, raw)})
    for offset, args in _calls(source, r"\.open\s*\("):
        method = _string_value(args[0]) if args else None
        if method is None or method.upper() not in METHODS or len(args) < 2:
            continue
        env, _ = _environment(declarations, offset)
        results.append({"file": path, "line": line(offset), "url": resolve(args[1], env),
                        "expression": args[1][:120], "method": method.upper()})
    return results


class _Forms(HTMLParser):
    def __init__(self):
        super().__init__()
        self.forms = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "form" and values.get("action"):
            self.forms.append({"url": values["action"], "method": (values.get("method") or "GET").upper(),
                               "line": self.getpos()[0], "expression": values["action"][:120]})


def html_calls(path, source):
    parser = _Forms()
    parser.feed(source)
    return [{"file": path, **form} for form in parser.forms]


def _normalise(url):
    """('/path/segments', external?) with query and fragment removed; dynamic parts stay DYNAMIC."""
    url = re.split(r"[?#]", url, maxsplit=1)[0]
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:|^//", url):
        return url, True
    if not url.startswith("/"):
        url = "/" + url.removeprefix("./")
    if len(url) > 1:
        url = url.rstrip("/") or "/"
    return url, False


def _segments(path):
    return [segment for segment in path.split("/")[1:]] if path != "/" else []


def _route_matches(route_path, url):
    route, call = _segments(route_path), _segments(url)
    for index, segment in enumerate(route):
        if re.fullmatch(r"\{[^}:]+:path\}", segment):
            return len(call) > index
        if index >= len(call):
            return False
        if re.fullmatch(r"\{[^}]+\}", segment):
            continue
        if DYNAMIC in call[index] or call[index] != segment:
            return False
    return len(route) == len(call)


def _display(url):
    return url.replace(DYNAMIC, "{…}")


def findings(files):
    """Wiring findings for a generated project; empty when it has no browser UI."""
    from backend.services.project_context import routes

    pages = {path: source for path, source in files.items() if path.startswith("web/")}
    if not pages:
        return []
    try:
        defined = sorted(routes(files))
    except SyntaxError:
        return []  # The Python syntax finding already blocks approval.
    calls = []
    for path, source in sorted(pages.items()):
        if path.endswith(".js"):
            calls += javascript_calls(path, source)
        elif path.endswith((".html", ".htm")):
            calls += html_calls(path, source)
    results, used = [], set()
    for call in calls:
        where = {"stage": "wiring", "file": call["file"], "line": call["line"]}
        if call["url"] is None or call["url"].startswith(DYNAMIC) or call["method"] is None:
            unknown = "HTTP method" if call["method"] is None else "URL"
            results.append({**where, "severity": "warning", "rule": "unresolved-target",
                            "message": f"UI request target {call['expression']!r} has a {unknown} that cannot be "
                                       "resolved statically; check by hand that it calls a defined route"})
            continue
        url, external = _normalise(call["url"])
        if external:
            results.append({**where, "severity": "error", "rule": "external-target",
                            "message": f"UI calls external URL {_display(url)}; generated apps may call only their own routes"})
            continue
        if url.startswith("/assets/"):
            if "GET /assets" in defined and ("web" + url) in files and call["method"] in {"GET", "HEAD"}:
                continue
            results.append({**where, "severity": "error", "rule": "unmatched-route",
                            "message": f"UI requests {call['method']} {_display(url)}, which is not a served asset"})
            continue
        if url == "/metrics" and call["method"] == "GET" and "GET /metrics" in defined:
            used.add("GET /metrics")
            continue
        same_path = [route for route in defined if _route_matches(route.split(" ", 1)[1], url)]
        method = "GET" if call["method"] == "HEAD" else call["method"]
        match = next((route for route in same_path if route.split(" ", 1)[0] == method), None)
        if match:
            used.add(match)
            continue
        detail = (" (defined only for " + ", ".join(sorted({r.split(' ', 1)[0] for r in same_path})) + ")"
                  if same_path else "")
        dynamic = " A dynamic segment matches only a path parameter." if DYNAMIC in url else ""
        results.append({**where, "severity": "error", "rule": "unmatched-route",
                        "message": f"UI calls {call['method']} {_display(url)} but app/main.py defines no matching "
                                   f"route{detail}.{dynamic}"})
    unresolved = any(item["rule"] == "unresolved-target" for item in results)
    for route in defined:
        if route in used or route in SCAFFOLD or route.split(" ", 1)[0] in {"HEAD", "OPTIONS"}:
            continue
        results.append({"stage": "wiring", "severity": "info", "rule": "unused-route", "file": "app/main.py",
                        "line": None, "message": f"Route {route} is defined but the UI never calls it"
                        + (" (an unresolved UI request might)" if unresolved else "")})
    return results
