"""Identify the portable assets reachable from the explicitly mapped local views."""

import posixpath
import re
import shutil
from collections.abc import Iterator
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urldefrag, urljoin, urlsplit

from ...file_import import ASSET_FORMATS, ENTRY_FORMATS, Mapping
from .archive import check_deadline, safe_parts

_HTML_SUFFIXES = {".html", ".htm"}
_EDITABLE_SUFFIXES = {".jsx", ".ts", ".tsx", ".vue", ".svelte"}
_CSS_COMMENT = r"/\*[\s\S]*?\*/"
_CSS_TRIVIA = rf"(?:\s|{_CSS_COMMENT})*+"
_CSS_STRING = r""""(?:\\[\s\S]|[^"\\])*"|'(?:\\[\s\S]|[^'\\])*'"""
_CSS_URL = re.compile(
    rf"""(?<![\w-])url\({_CSS_TRIVIA}(?:(?P<quoted>{_CSS_STRING})|(?P<bare>[^\s"')]+))"""
    rf"{_CSS_TRIVIA}\)|@import{_CSS_TRIVIA}(?P<imported>{_CSS_STRING})"
    rf"|{_CSS_COMMENT}|{_CSS_STRING}",
    re.IGNORECASE,
)
_JS_COMMENT = r"//[^\r\n\u2028\u2029]*|/\*[\s\S]*?\*/"
_JS_TRIVIA = rf"(?:\s|{_JS_COMMENT})*+"
_JS_STRING = r""""(?:\\[\s\S]|[^"\\])*"|'(?:\\[\s\S]|[^'\\])*'"""
_JS_NAME = r"[\w$]++"
_JS_NAMED_BINDINGS = rf"""\{{(?:{_JS_COMMENT}|{_JS_STRING}|[^{{}}'"/]|/(?![/*]))*+\}}"""
_JS_AS = rf"{_JS_TRIVIA}as(?![\w$]){_JS_TRIVIA}"
_JS_FROM = rf"{_JS_TRIVIA}from{_JS_TRIVIA}"
_JS_IMPORT_BINDINGS = rf"(?:{_JS_NAMED_BINDINGS}|\*{_JS_AS}{_JS_NAME})"
_JS_IMPORT_CLAUSE = (
    rf"(?:{_JS_NAME}(?:{_JS_TRIVIA},{_JS_TRIVIA}{_JS_IMPORT_BINDINGS})?|{_JS_IMPORT_BINDINGS})"
)
_JS_EXPORT_CLAUSE = rf"(?:{_JS_NAMED_BINDINGS}|\*(?:{_JS_AS}(?:{_JS_NAME}|{_JS_STRING}))?)"
# Match regular expression literals where a preceding token expects an operand.
# A slash after an operand can be division and must not hide a module reference.
_JS_REGEX_PREFIX = r"(?:\A|(?<=[=(:,;!?&|{\[]))"
_JS_REGEX_ESCAPE = r"\\[^\r\n\u2028\u2029]"
_JS_REGEX_CLASS = rf"\[(?:{_JS_REGEX_ESCAPE}|[^\]\\\r\n\u2028\u2029])*+\]"
_JS_REGEX = (
    rf"{_JS_REGEX_PREFIX}\s*+/(?![*/])"
    rf"(?:{_JS_REGEX_ESCAPE}|{_JS_REGEX_CLASS}|[^/\[\\\r\n\u2028\u2029])++/[a-zA-Z]*+"
)
_JS_MODULE_REFERENCE = re.compile(
    # Scan ordinary module clauses and literal calls in one pass so their keywords
    # inside comments, quoted text and member access do not start a match.
    rf"(?<!\.)\.(?!\.){_JS_TRIVIA}(?:import|export)(?![\w$])"
    rf"|(?<![\w$])import(?![\w$]){_JS_TRIVIA}(?:"
    rf"\({_JS_TRIVIA}(?P<dynamic>{_JS_STRING}){_JS_TRIVIA}(?=[,)])"
    rf"|(?:{_JS_IMPORT_CLAUSE}{_JS_FROM})?(?P<imported>{_JS_STRING}))"
    rf"|(?<![\w$])export(?![\w$]){_JS_TRIVIA}{_JS_EXPORT_CLAUSE}{_JS_FROM}"
    rf"(?P<exported>{_JS_STRING})"
    rf"|{_JS_REGEX}|{_JS_COMMENT}|{_JS_STRING}|`(?:\\[\s\S]|[^`\\])*`"
)
_SRCSET_TOKEN = re.compile(r"[^ ,\t\n\r\f][^\t\n\r\f ]*")
_SRC_TAGS = {
    "audio",
    "embed",
    "frame",
    "iframe",
    "img",
    "input",
    "script",
    "source",
    "track",
    "video",
}
_LINK_RELS = {"stylesheet", "icon", "preload", "modulepreload"}
_MAX_TEXT_BYTES = 16 * 1024 * 1024


def _css_urls(text: str) -> Iterator[str]:
    for match in _CSS_URL.finditer(text):
        literal = match["quoted"] or match["imported"]
        if literal is not None:
            yield literal[1:-1]
        elif match["bare"] is not None:
            yield match["bare"]


def _srcset_urls(value: str) -> Iterator[str]:
    position = 0
    while match := _SRCSET_TOKEN.search(value, position):
        token = match[0]
        if not token.lower().startswith("data:") and "," in token:
            url, _, _ = token.partition(",")
            yield url
            position = match.start() + len(url) + 1
            continue
        if token.endswith(","):
            yield token.rstrip(",")
            position = match.end()
            continue
        yield token
        separator = value.find(",", match.end())
        if separator == -1:
            return
        position = separator + 1


class _Resources(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.urls: list[str] = []
        self._text_kind: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value for name, value in attrs if value is not None}
        if tag == "base" and "href" in values:
            raise ValueError("Claude Design HTML with a base URL is unavailable for local capture")
        if tag in _SRC_TAGS and "src" in values:
            self.urls.append(values["src"])
        if tag in {"img", "source"} and "srcset" in values:
            self.urls.extend(_srcset_urls(values["srcset"]))
        if tag == "video" and "poster" in values:
            self.urls.append(values["poster"])
        if tag == "object" and "data" in values:
            self.urls.append(values["data"])
        if tag in {"image", "use"}:
            self.urls.extend(values[key] for key in ("href", "xlink:href") if key in values)
        if tag == "link" and _LINK_RELS.intersection(values.get("rel", "").lower().split()):
            if "href" in values:
                self.urls.append(values["href"])
            if "imagesrcset" in values:
                self.urls.extend(_srcset_urls(values["imagesrcset"]))
        if "style" in values:
            self.urls.extend(_css_urls(values["style"]))
        script_type = values.get("type", "").strip().lower()
        if tag == "style" or (
            tag == "script"
            and script_type in {"", "module", "text/javascript", "application/javascript"}
        ):
            self._text_kind = tag

    def handle_endtag(self, tag: str) -> None:
        if tag == self._text_kind:
            self._text_kind = None

    def handle_data(self, data: str) -> None:
        if self._text_kind == "style":
            self.urls.extend(_css_urls(data))
        elif self._text_kind == "script":
            self.urls.extend(_module_urls(data))


def _module_urls(text: str) -> Iterator[str]:
    for match in _JS_MODULE_REFERENCE.finditer(text):
        literal = match["imported"] or match["exported"] or match["dynamic"]
        if literal is None:
            continue
        url = literal[1:-1]
        if "\\" in url:
            raise ValueError(
                "Claude Design escaped module specifiers are unavailable for local capture"
            )
        if not url.startswith(("./", "../", "/", "https:", "http:", "data:")):
            raise ValueError("Claude Design editable source requires a self-contained built export")
        yield url


def _resource_urls(file: Path) -> list[str]:
    kind = file.suffix.lower()
    if kind not in _HTML_SUFFIXES | {".css", ".svg", ".js", ".mjs"}:
        return []
    if file.stat().st_size > _MAX_TEXT_BYTES:
        raise ValueError("Claude Design text resource exceeds its inspection size limit")
    try:
        text = file.read_text(encoding="utf-8-sig")
    except UnicodeError as error:
        raise ValueError("Claude Design HTML, CSS and scripts must use UTF-8") from error
    if kind == ".css":
        return list(_css_urls(text))
    if kind in {".js", ".mjs"}:
        return list(_module_urls(text))
    parser = _Resources()
    try:
        parser.feed(text)
        parser.close()
    except AssertionError as error:
        raise ValueError("Claude Design HTML is unreadable") from error
    return parser.urls


def _asset_path(parent: str, value: str) -> str | None:
    try:
        url = urlsplit(value.strip())
    except ValueError as error:
        raise ValueError("Claude Design contains an invalid resource URL") from error
    try:
        path = unquote(url.path, errors="strict")
    except UnicodeError as error:
        raise ValueError("Claude Design contains an invalid resource path encoding") from error
    if not path:
        return None
    rooted = path.removeprefix("/") if path.startswith("/") else posixpath.join(parent, path)
    canonical = posixpath.normpath(rooted)
    safe_parts(canonical)
    if Path(canonical).suffix.lower() in _EDITABLE_SUFFIXES:
        raise ValueError("Claude Design editable source requires a self-contained built export")
    return canonical


def selected_assets(
    root: Path, inventory: dict[str, str], mapping: Mapping, destination: Path, deadline: float
) -> None:
    """Copy only mapped deliverables and their discoverable static resources for the web runner."""
    entries = [case.entry for case in mapping.cases]
    has_view = any(Path(name).suffix.lower() in ENTRY_FORMATS for name in inventory)
    has_source = any(
        Path(name).name == "package.json"
        or Path(name).suffix.lower() in _EDITABLE_SUFFIXES | {".js", ".mjs", ".css"}
        for name in inventory
    )
    for entry in entries:
        safe_parts(entry)
        suffix = Path(entry).suffix.lower()
        if suffix in ENTRY_FORMATS and entry in inventory:
            continue
        if suffix in _EDITABLE_SUFFIXES or (not has_view and has_source):
            raise ValueError("Claude Design editable source requires a self-contained built export")
        raise ValueError("Claude Design case maps to an unavailable HTML or PNG entry")

    offline = {item.url: item.path for item in mapping.offline_resources or []}
    pending: set[tuple[str, str | None]] = {(entry, None) for entry in entries}
    for url, path in offline.items():
        safe_parts(path)
        pending.add((path, url))
    visited: set[tuple[str, str | None]] = set()
    copied: set[str] = set()
    while pending:
        check_deadline(deadline)
        name, origin = pending.pop()
        if name not in inventory or Path(name).suffix.lower() not in ASSET_FORMATS:
            raise ValueError(f"Claude Design resource is unavailable: {name}")
        file = root / name
        if name not in copied:
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file, target)
            copied.add(name)
        visited.add((name, origin))
        for url in _resource_urls(file):
            resource = _asset_location(name, url, origin, offline)
            if resource is not None and resource not in visited:
                pending.add(resource)


def _asset_location(
    parent: str, url: str, origin: str | None, offline: dict[str, str]
) -> tuple[str, str | None] | None:
    url = url.strip()
    if not url or url.startswith("#") or url.lower().startswith("data:"):
        return None
    try:
        split = urlsplit(url)
        remote = urldefrag(urljoin(origin, url) if origin else url)[0]
    except ValueError as error:
        raise ValueError("Claude Design contains an invalid resource URL") from error
    if origin or split.scheme or split.netloc:
        local = offline.get(remote)
        if local is None:
            raise ValueError("Claude Design export requires an unavailable external asset")
        return local, remote
    path = _asset_path(posixpath.dirname(parent), url)
    return (path, None) if path is not None else None
