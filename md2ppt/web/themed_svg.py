"""Inline the self-contained subset of SVG used by the web theme."""

import re

from lxml import etree
import tinycss2


_NS = "http://www.w3.org/2000/svg"
_XLINK = "{http://www.w3.org/1999/xlink}href"
_FALLBACKS = {
    "--svg4ppt-fallback-" + name
    for name in (
        "dark-1", "dark-2", "light-1", "light-2", "hyperlink", "followed-hyperlink",
        "font-body", *(f"accent-{index}" for index in range(1, 7)),
    )
}
_TAGS = frozenset("""
    svg g defs symbol use title desc style path rect circle ellipse line polyline polygon
    text tspan textPath linearGradient radialGradient stop pattern clipPath mask marker
""".split())
_FRAGMENT = re.compile(r"#[\w.:-]+\Z")
_FUNCTIONS = frozenset("""
    var calc min max clamp rgb rgba hsl hsla hwb lab lch oklab oklch color color-mix
    matrix matrix3d translate translatex translatey translatez translate3d scale scalex
    scaley scalez scale3d rotate rotatex rotatey rotatez rotate3d skew skewx skewy
    perspective cubic-bezier steps linear
""".split())


def _safe_values(tokens):
    for token in tokens:
        if token.type == "url":
            if not _FRAGMENT.fullmatch(token.value):
                return False
        elif token.type == "function":
            if token.lower_name == "url":
                parts = [part for part in token.arguments if part.type != "whitespace"]
                if len(parts) != 1 or parts[0].type != "string" or not _FRAGMENT.fullmatch(parts[0].value):
                    return False
            elif token.lower_name not in _FUNCTIONS or not _safe_values(token.arguments):
                return False
        elif token.type in {"() block", "[] block"}:
            if not _safe_values(token.content):
                return False
        elif token.type in {"error", "{} block"}:
            return False
    return True


def _declarations(tokens):
    items = tinycss2.parse_declaration_list(tokens, skip_comments=True, skip_whitespace=True)
    if any(item.type != "declaration" or not _safe_values(item.value) for item in items):
        raise ValueError("Unsupported SVG CSS declaration")
    return items


def _inspect_rules(rules, fallbacks=None):
    for rule in rules:
        if rule.type == "qualified-rule":
            declarations = _declarations(rule.content)
            if fallbacks is not None and tinycss2.serialize(rule.prelude).strip() == "svg":
                fallbacks.update(item.name for item in declarations if item.value)
        elif rule.type == "at-rule" and rule.lower_at_keyword in {"media", "keyframes"} and rule.content is not None:
            _inspect_rules(tinycss2.parse_rule_list(rule.content, skip_comments=True, skip_whitespace=True))
        else:
            raise ValueError("Unsupported SVG CSS rule")


def read_themed_svg(path, alt):
    """Return HTML-compatible SVG markup when the file can be safely inlined."""
    try:
        parser = etree.XMLParser(
            resolve_entities=False, no_network=True, remove_comments=True, remove_pis=True,
        )
        tree = etree.parse(path, parser=parser)
        root = tree.getroot()
        if tree.docinfo.doctype or root.tag != f"{{{_NS}}}svg":
            return None

        fallbacks = set()
        for element in root.iter():
            if not isinstance(element.tag, str):
                continue
            tag = etree.QName(element)
            if tag.namespace != _NS or tag.localname not in _TAGS or element.prefix:
                return None
            if tag.localname in {"title", "desc", "style"} and len(element):
                return None
            if tag.localname == "style":
                _inspect_rules(tinycss2.parse_stylesheet(
                    element.text or "", skip_comments=True, skip_whitespace=True,
                ), fallbacks)
            for name, value in element.attrib.items():
                lower = name.lower()
                if lower.startswith("on") or (name.startswith("{") and name != _XLINK):
                    return None
                if lower in {"href", _XLINK.lower()}:
                    if not _FRAGMENT.fullmatch(value):
                        return None
                elif lower == "style":
                    _declarations(value)
                elif lower in {"fill", "stroke", "clip-path", "mask", "marker", "marker-start",
                               "marker-mid", "marker-end", "filter", "cursor", "color-profile"}:
                    if not _safe_values(tinycss2.parse_component_value_list(value)):
                        return None
                elif lower in {"src", "srcset", "ping", "xmlns"}:
                    return None
        if not _FALLBACKS <= fallbacks:
            return None
        if alt:
            root.set("role", "img")
            root.attrib.pop("aria-labelledby", None)
            root.set("aria-label", alt)
        return etree.tostring(root, encoding="unicode", with_tail=False)
    except (OSError, ValueError, etree.XMLSyntaxError):
        return None
