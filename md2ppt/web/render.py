"""Safe HTML renderer for the shared slide JSON representation."""

import html
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

from .themed_svg import read_themed_svg

import mistune
from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import TextLexer, get_lexer_by_name


_SAFE_LINK_SCHEMES = {"http", "https", "mailto", "tel"}
_IMAGE_SUFFIXES = {".apng", ".avif", ".gif", ".jpeg", ".jpg", ".png", ".svg", ".webp"}
_STYLESHEETS = ("/assets/vendor/reveal/dist/reveal.css", "/assets/theme.css")
# Reveal's top-level axis represents chapters and its nested axis represents
# slides within a chapter. Match transition motion to the transposed controls.
_TRANSITION_CSS = """
#reveal.reveal.slide:not(.overview) .slides > section:not([data-transition]).past { transform: translateY(-150%); }
#reveal.reveal.slide:not(.overview) .slides > section:not([data-transition]).future { transform: translateY(150%); }
#reveal.reveal.slide:not(.overview) .slides > section > section:not([data-transition]).past { transform: translateX(-150%); }
#reveal.reveal.slide:not(.overview) .slides > section > section:not([data-transition]).future { transform: translateX(150%); }
"""
# Copy button icons. player.js sets data-state="copied" or "failed" and the
# theme CSS chooses which icon is visible.
_ICON_ATTRS = (
    'viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" '
    'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"'
)
_COPY_ICONS = (
    f'<svg class="copy-icon copy-icon-copy" {_ICON_ATTRS}>'
    '<rect x="9" y="9" width="12" height="12" rx="2"/>'
    '<path d="M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1"/></svg>'
    f'<svg class="copy-icon copy-icon-copied" {_ICON_ATTRS}><path d="M20 6 9 17l-5-5"/></svg>'
    f'<svg class="copy-icon copy-icon-failed" {_ICON_ATTRS}><path d="M18 6 6 18M6 6l12 12"/></svg>'
)
_SCRIPTS = (
    "/assets/vendor/reveal/dist/reveal.js",
    "/assets/vendor/reveal/dist/plugin/notes.js",
    "/assets/player.js",
)


def _text(value):
    return html.escape("" if value is None else str(value), quote=False)


def _attr(value):
    return html.escape("" if value is None else str(value), quote=True)


def _safe_link(url):
    url = str(url or "").strip()
    parts = urlsplit(url)
    if parts.scheme.lower() in _SAFE_LINK_SCHEMES:
        return url
    if parts.scheme or url.startswith("//"):
        return None
    if any(ord(char) < 32 for char in url):
        return None
    return url


def _render_link(content, href, title=None):
    target = ' target="_blank"' if href and not href.startswith("#") else ""
    title_attr = f' title="{_attr(title)}"' if title else ""
    return f'<a href="{_attr(href)}"{target} rel="noopener noreferrer"{title_attr}>{content}</a>'


def _render_runs(runs):
    rendered = []
    for run in runs or []:
        content = _text(run.get("text", ""))
        if run.get("monospace"):
            content = f"<code>{content}</code>"
        if run.get("bold"):
            content = f"<strong>{content}</strong>"
        if run.get("italic"):
            content = f"<em>{content}</em>"
        href = _safe_link(run.get("hyperlink"))
        if href:
            content = _render_link(content, href)
        rendered.append(content)
    return "".join(rendered)


def _build_list_tree(items):
    root = []
    ancestors = []
    for item in items or []:
        # json2slide stores top-level list items at depth 0.
        depth = max(0, int(item.get("depth", 0) or 0)) + 1
        while len(ancestors) >= depth:
            ancestors.pop()
        node = {"item": item, "children": []}
        if depth == 1 or not ancestors:
            root.append(node)
        else:
            ancestors[-1]["children"].append(node)
        ancestors.append(node)
    return root


def _render_list_nodes(nodes):
    output = []
    index = 0
    while index < len(nodes):
        ordered = bool(nodes[index]["item"].get("ordered"))
        tag = "ol" if ordered else "ul"
        output.append(f"<{tag}>")
        while index < len(nodes) and bool(nodes[index]["item"].get("ordered")) == ordered:
            node = nodes[index]
            output.append(f"<li>{_render_runs(node['item'].get('runs', []))}")
            if node["children"]:
                output.append(_render_list_nodes(node["children"]))
            output.append("</li>")
            index += 1
        output.append(f"</{tag}>")
    return "".join(output)


def _render_code(token):
    raw = str(token.get("raw", ""))
    language = str(token.get("lang", "") or "").strip().split()[0:1]
    options = {"stripnl": False, "ensurenl": False}
    try:
        lexer = get_lexer_by_name(language[0], **options) if language else TextLexer(**options)
    except Exception:
        lexer = TextLexer(**options)
    highlighted = highlight(raw, lexer, HtmlFormatter(nowrap=True))
    if not raw.endswith(("\n", "\r")):
        highlighted = highlighted.removesuffix("\n")
    label = _text(lexer.name) if language and not isinstance(lexer, TextLexer) else ""
    return (
        '<div class="code-window">'
        f'<div class="code-window-bar"><span>{label}</span>'
        '<button class="copy-code" type="button" title="복사" aria-label="복사">'
        + _COPY_ICONS
        + '<span class="copy-status sr-only" aria-live="polite"></span></button></div>'
        f'<pre class="code"><code>{highlighted}</code></pre></div>'
    )


def _resolve_image(url, input_path, register_asset, diagnostics, slide_number):
    url = str(url or "").strip()
    absolute_windows_path = bool(re.match(r"^[A-Za-z]:[\\/]", url))
    parts = urlsplit(url) if not absolute_windows_path else None
    if parts and parts.scheme.lower() in {"http", "https"}:
        return url, None
    if (parts and parts.scheme) or url.startswith("//"):
        diagnostics.append(f"Slide {slide_number}: unsupported image URL: {url}")
        return None, None

    # json2slide already decoded local paths. Parsing or decoding again would
    # turn filename '#' and '%' characters into URL fragments or escapes.
    relative_path = url.replace("/", os.sep)
    if re.match(r"^[A-Za-z]:[\\/]", relative_path) or os.path.isabs(relative_path):
        image_path = Path(relative_path)
    else:
        image_path = Path(input_path).parent / relative_path
    image_path = image_path.resolve()
    if image_path.suffix.lower() not in _IMAGE_SUFFIXES:
        diagnostics.append(f"Slide {slide_number}: unsupported image file type: {url}")
        return None, None
    if not image_path.is_file():
        diagnostics.append(f"Slide {slide_number}: image not found: {url}")
        return None, None
    return register_asset(image_path), image_path


def _render_token(token, input_path, register_asset, diagnostics, slide_number):
    token_type = token.get("type")
    if token_type == "paragraph":
        return f"<p>{_render_runs(token.get('runs', []))}</p>"
    if token_type == "heading":
        level = min(6, max(3, int(token.get("level", 3) or 3)))
        return f"<h{level}>{_render_runs(token.get('runs', []))}</h{level}>"
    if token_type == "list":
        return _render_list_nodes(_build_list_tree(token.get("children", [])))
    if token_type == "block_quote":
        return f"<blockquote>{_render_runs(token.get('runs', []))}</blockquote>"
    if token_type == "code":
        return _render_code(token)
    if token_type == "image":
        src, image_path = _resolve_image(
            token.get("url", ""), input_path, register_asset, diagnostics, slide_number
        )
        alt = token.get("alt", "")
        if not src:
            return f'<div class="missing-image" role="img" aria-label="{_attr(alt)}">Image unavailable: {_text(token.get("url", ""))}</div>'
        image = f'<img src="{_attr(src)}" alt="{_attr(alt)}">'
        if image_path is not None and image_path.suffix.lower() == ".svg":
            svg = read_themed_svg(image_path, alt)
            if svg is not None:
                # A viewBox provides an aspect ratio, so give the flex wrapper a width.
                image = (
                    '<div class="themed-svg" style="display:flex;justify-content:center;'
                    'width:100%;max-height:100%;min-height:0">'
                    '<template shadowrootmode="open">'
                    '<style>svg{display:block;max-width:100%;max-height:100%}</style>'
                    f'{svg}</template>{image}</div>'
                )
        caption = f'<figcaption>{_text(alt)}</figcaption>' if alt else ""
        return f'<figure>{image}{caption}</figure>'
    if token_type == "table":
        parts = ['<div class="table-scroll"><table>']
        if token.get("head"):
            parts.append("<thead><tr>")
            for cell in token["head"]:
                align = cell.get("align", "")
                align_attr = f' data-align="{align}"' if align in {"left", "center", "right"} else ""
                parts.append(f"<th{align_attr}>{_render_runs(cell.get('runs', []))}</th>")
            parts.append("</tr></thead>")
        parts.append("<tbody>")
        for row in token.get("body", []):
            parts.append("<tr>")
            for cell in row:
                align = cell.get("align", "")
                align_attr = f' data-align="{align}"' if align in {"left", "center", "right"} else ""
                parts.append(f"<td{align_attr}>{_render_runs(cell.get('runs', []))}</td>")
            parts.append("</tr>")
        parts.append("</tbody></table></div>")
        return "".join(parts)
    return ""


def _render_placeholder(placeholder, input_path, register_asset, diagnostics, slide_number):
    return "".join(
        _render_token(token, input_path, register_asset, diagnostics, slide_number)
        for token in (placeholder or [])
    )


class _SafeNotesRenderer(mistune.HTMLRenderer):
    """Render note Markdown while escaping raw HTML and unsafe links."""

    def __init__(self):
        super().__init__(escape=True)

    def link(self, text, url, title=None):
        safe_url = _safe_link(url)
        if safe_url is None:
            return text
        return _render_link(text, safe_url, title)

    def image(self, text, url, title=None):
        # Note images are not registered as slide assets. Keep their safe alt text.
        return text


def _render_notes(notes):
    renderer = _SafeNotesRenderer()
    markdown = mistune.create_markdown(renderer=renderer, plugins=["table"])
    rendered = [markdown(str(note)) for note in (notes or []) if str(note).strip()]
    if not rendered:
        return ""
    return '<aside class="notes">' + "".join(rendered) + "</aside>"


def _render_body_slide(slide, body_index, screen_index, input_path, register_asset, diagnostics):
    slide_number = body_index + 1
    title = _render_runs(slide.get("title", {}).get("runs", []))
    layout = str(slide.get("layout", "") or "")
    placeholders = slide.get("placeholders") or [[]]
    supported_layouts = {
        "section_header",
        "title_and_content",
        "two_content",
        "content_with_caption",
        "two_images",
    }
    if layout not in supported_layouts:
        if layout:
            diagnostics.append(
                f'레이아웃을 알 수 없어 기본 배치를 사용합니다 (슬라이드 {slide_number}: "{layout}").'
            )
        layout_class = "fallback"
    else:
        layout_class = re.sub(r"[^a-zA-Z0-9_-]", "-", layout)
    if slide.get("shapes"):
        shape_names = ", ".join(str(name) for name in slide["shapes"].keys())
        diagnostics.append(
            f"웹 미리보기에서 이름 있는 도형을 지원하지 않습니다 (슬라이드 {slide_number}: {shape_names})."
        )

    slots = []
    for placeholder in placeholders:
        slots.append(
            '<div class="placeholder">'
            + _render_placeholder(placeholder, input_path, register_asset, diagnostics, slide_number)
            + "</div>"
        )
    if not slots:
        slots = ['<div class="placeholder"></div>']
    slot_count = max(1, len(slots))
    slot_columns = 1 if slot_count <= 1 else 2 if slot_count <= 4 else 3
    return (
        f'<section id="slide-{screen_index + 1}" class="slide body-slide layout-{layout_class}" data-slide-number="{screen_index + 1}" aria-label="Slide {slide_number}">'
        f'<div class="slide-inner">'
        f'<header class="slide-heading">{f"<h1>{title}</h1>" if title else ""}</header>'
        f'<div class="slide-content" data-layout="{_attr(layout)}" data-slot-count="{slot_count}" data-slot-columns="{slot_columns}">{"".join(slots)}</div>'
        + _render_notes(slide.get("notes", []))
        + "</div></section>"
    )


def _vertical_chapter_groups(chapters, slide_count):
    """Map each explicit H1 chapter to its contiguous body slide range."""
    chapter_starts = []
    for chapter in chapters or []:
        start = chapter.get("index")
        if not isinstance(start, int) or isinstance(start, bool) or not 0 <= start < slide_count:
            continue

        module_indexes = {
            module.get("index")
            for module in chapter.get("modules", [])
            if isinstance(module.get("index"), int)
            and not isinstance(module.get("index"), bool)
        }
        # json2slide creates this synthetic entry when an H2 appears before any H1.
        if chapter.get("title") == "제목없음" and start in module_indexes:
            continue
        chapter_starts.append((start, str(chapter.get("title", ""))))

    chapter_starts.sort(key=lambda item: item[0])
    groups = {}
    for position, (start, title) in enumerate(chapter_starts):
        end = chapter_starts[position + 1][0] if position + 1 < len(chapter_starts) else slide_count
        if end > start:
            groups[start] = {"title": title, "indexes": list(range(start, end))}
    return groups


def render_presentation(
    result,
    *,
    no_toc=False,
    register_asset=None,
    diagnostics_out=None,
    reload_revision=None,
    resource_urls=None,
    content_security_policy=None,
    license_notice=None,
):
    """Render one complete presentation page from a PipelineResult."""
    if register_asset is None:
        register_asset = lambda path: "/assets/unavailable"
    slide_data = result.slide_data
    frontmatter = slide_data.get("frontmatter") or {}
    if not isinstance(frontmatter, dict):
        frontmatter = {}
    title_value = frontmatter.get("title")
    title = str(title_value) if title_value else ""
    document_title = title or Path(result.input_path).stem
    subtitle = str(frontmatter.get("subtitle") or "")
    author = str(frontmatter.get("author") or "")

    chapters = (slide_data.get("toc") or {}).get("chapters") or []
    include_toc = bool(chapters) and not no_toc
    body_offset = 1 + int(include_toc)
    body_slides = slide_data.get("slides") or []
    diagnostics = list(result.diagnostics)

    slides = [
        '<section id="slide-1" class="slide cover-slide" data-slide-number="1" aria-label="Cover">'
        '<div class="cover-content">'
        f'{f"<h1>{_text(title)}</h1>" if title else ""}'
        f'{f"<p class=\"subtitle\">{_text(subtitle)}</p>" if subtitle else ""}'
        f'{f"<p class=\"author\">{_text(author)}</p>" if author else ""}'
        '</div></section>'
    ]

    if include_toc:
        toc_items = []
        for chapter in chapters:
            chapter_index = chapter.get("index")
            target = body_offset + chapter_index if isinstance(chapter_index, int) else None
            if target is not None and 0 <= chapter_index < len(body_slides):
                toc_items.append(
                    f'<li><a href="#/slide-{target + 1}">{_text(chapter.get("title", ""))}</a>'
                )
                modules = []
                for module in chapter.get("modules", []):
                    module_index = module.get("index")
                    if isinstance(module_index, int) and 0 <= module_index < len(body_slides):
                        modules.append(
                            f'<li><a href="#/slide-{body_offset + module_index + 1}">{_text(module.get("title", ""))}</a></li>'
                        )
                if modules:
                    toc_items.append("<ul>" + "".join(modules) + "</ul>")
                toc_items.append("</li>")
        slides.append(
            '<section id="slide-2" class="slide toc-slide" data-slide-number="2" aria-label="Contents">'
            '<div class="toc-content">'
            '<nav aria-label="Table of contents"><ul class="toc-list">'
            + "".join(toc_items)
            + '</ul></nav></div></section>'
        )

    def render_body_slide(index):
        return _render_body_slide(
            body_slides[index],
            index,
            body_offset + index,
            result.input_path,
            register_asset,
            diagnostics,
        )

    vertical_groups = _vertical_chapter_groups(chapters, len(body_slides))
    body_index = 0
    while body_index < len(body_slides):
        group = vertical_groups.get(body_index)
        if group and len(group["indexes"]) > 1:
            slides.append(f'<section class="slide-stack" aria-label="{_attr(group["title"])}">')
            slides.extend(render_body_slide(index) for index in group["indexes"])
            slides.append("</section>")
            body_index = group["indexes"][-1] + 1
        else:
            slides.append(render_body_slide(body_index))
            body_index += 1

    unique_diagnostics = list(dict.fromkeys(diagnostics))
    warning_list = "".join(f"<li>{_text(message)}</li>" for message in unique_diagnostics)
    if diagnostics_out is not None:
        diagnostics_out.extend(unique_diagnostics)
    warnings_html = (
        f'<details class="diagnostics"><summary>문서 점검 · {len(unique_diagnostics)}건</summary><ul>{warning_list}</ul></details>'
        if warning_list
        else '<details class="diagnostics" hidden></details>'
    )
    escaped_title = _text(document_title)
    reload_meta = (
        f'<meta name="md2ppt-revision" content="{int(reload_revision)}">'
        if reload_revision is not None
        else ""
    )
    csp_meta = (
        f'<meta http-equiv="Content-Security-Policy" content="{_attr(content_security_policy)}">'
        if content_security_policy
        else ""
    )
    if resource_urls is None:
        resource_urls = {url: url for url in (*_STYLESHEETS, *_SCRIPTS)}
    stylesheets = "".join(
        f'<link rel="stylesheet" href="{_attr(resource_urls[url])}">'
        for url in _STYLESHEETS
    )
    scripts = "".join(
        f'<script src="{_attr(resource_urls[url])}" defer></script>'
        for url in _SCRIPTS
    )
    license_comment = f"\n<!--\n{license_notice}\n-->\n" if license_notice else ""
    return (
        "<!doctype html><html lang=\"ko\"><head><meta charset=\"utf-8\">"
        + csp_meta
        + '<meta name="viewport" content="width=device-width, initial-scale=1">'
        + reload_meta
        + f"<title>{escaped_title}</title>"
        + stylesheets
        + f"<style>{_TRANSITION_CSS}</style>"
        + license_comment
        + "</head><body>"
        + '<main id="presentation" aria-label="Presentation">'
        + '<div id="reveal" class="reveal"><div class="slides">'
        + "".join(slides)
        + "</div>"
        + '<nav class="presentation-tools" aria-label="발표 도구">'
        + '<button id="fullscreen" type="button">전체 화면</button>'
        + '<button id="speaker-view" type="button">발표자 화면</button>'
        + "</nav>"
        + '<p id="player-status" class="sr-only" aria-live="polite"></p>'
        + "</div>"
        + warnings_html
        + "</main>"
        + scripts
        + '</body></html>'
    )
