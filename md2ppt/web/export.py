"""Bundle a web presentation and its local resources into one HTML file."""

from base64 import b64encode
import mimetypes
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import unquote, urlsplit

import tinycss2
from tinycss2.serializer import serialize_string_value

from .render import render_presentation


_CSS_TYPE = "text/css;charset=utf-8"
_FALLBACK_MEDIA_TYPES = {".apng": "image/apng", ".woff": "font/woff", ".woff2": "font/woff2"}


def data_url(content, media_type):
    return f"data:{media_type};base64,{b64encode(content).decode('ascii')}"


def _rewrite_css_urls(tokens, resolve, *, strings_are_urls=False):
    for token in tokens:
        if token.type == "url":
            url = serialize_string_value(resolve(token.value))
            token.representation = f'url("{url}")'
        elif token.type == "string" and strings_are_urls:
            token.representation = '"' + serialize_string_value(resolve(token.value)) + '"'
        elif token.type == "function":
            _rewrite_css_urls(
                token.arguments,
                resolve,
                strings_are_urls=token.lower_name in {"url", "image-set", "-webkit-image-set"},
            )
        elif token.type in {"{} block", "[] block", "() block"}:
            _rewrite_css_urls(token.content, resolve)


def _bundle_theme(css, css_path, read_file, embed_file, ancestors=()):
    if css_path in ancestors:
        raise ValueError(f"Circular CSS import: {css_path}")
    ancestors = (*ancestors, css_path)

    def resolve_url(url, *, is_import=False):
        if url.startswith("//"):
            return f"https:{url}"
        parts = urlsplit(url)
        if parts.scheme or not parts.path:
            return url
        path = (css_path.parent / unquote(parts.path)).resolve()
        if is_import:
            imported = _bundle_theme(
                read_file(path).decode("utf-8-sig"), path, read_file, embed_file, ancestors
            )
            embedded = data_url(imported.encode("utf-8"), _CSS_TYPE)
        else:
            embedded = embed_file(path)
        return f"{embedded}#{parts.fragment}" if parts.fragment else embedded

    rules = tinycss2.parse_stylesheet(css)
    for rule in rules:
        if rule.type == "at-rule" and rule.lower_at_keyword == "import":
            source = next(
                (token for token in rule.prelude if token.type not in {"whitespace", "comment"}),
                None,
            )
            if source is not None:
                _rewrite_css_urls(
                    [source], lambda url: resolve_url(url, is_import=True), strings_are_urls=True
                )
        elif getattr(rule, "content", None) is not None:
            _rewrite_css_urls(rule.content, resolve_url)
    return tinycss2.serialize(rule for rule in rules if rule.type != "error")


def export_presentation(
    result,
    output_path,
    *,
    no_toc,
    resource_urls,
    theme_css,
    theme_path,
    content_security_policy,
    license_notice,
    diagnostics_out,
):
    embedded_files = {}
    protected_paths = {Path(path).resolve() for path in result.dependencies}
    protected_paths.add(Path(result.input_path).resolve())
    resolved_output = output_path.resolve()

    def read_file(path):
        protected_paths.add(path)
        return path.read_bytes()

    def embed_file(path):
        if path not in embedded_files:
            media_type = (
                _FALLBACK_MEDIA_TYPES.get(path.suffix.lower())
                or mimetypes.guess_file_type(path)[0]
                or "application/octet-stream"
            )
            embedded_files[path] = data_url(read_file(path), media_type)
        return embedded_files[path]

    if theme_path is not None:
        protected_paths.add(theme_path)
        theme_css = _bundle_theme(theme_css, theme_path, read_file, embed_file)

    resource_urls = {
        **resource_urls,
        "/assets/theme.css": data_url(theme_css.encode("utf-8"), _CSS_TYPE),
    }
    page = render_presentation(
        result,
        no_toc=no_toc,
        register_asset=embed_file,
        diagnostics_out=diagnostics_out,
        resource_urls=resource_urls,
        content_security_policy=content_security_policy,
        license_notice=license_notice,
    )
    if resolved_output in protected_paths:
        raise ValueError(f"HTML output would overwrite an input file: {output_path}")

    temporary_path = None
    try:
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=output_path.parent,
            prefix=".md2ppt-",
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            temporary.write(page)
        temporary_path.replace(output_path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
