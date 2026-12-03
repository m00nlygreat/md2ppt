"""Prepare a static, theme-colored SVG for conversion to editable PPTX shapes."""

from dataclasses import dataclass
from math import isfinite
import re
from threading import Lock

from cssselect2 import ElementWrapper, Matcher, SelectorError, compile_selector_list
from lxml import etree
from pptx.enum.shapes import PP_PLACEHOLDER
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml import parse_xml
from pptx.oxml.ns import nsdecls, qn
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Emu, Pt
from svg2pptx.geometry.units import parse_length, parse_viewbox, px_to_emu
from svg2pptx.parser.paths import PathShape
from svg2pptx.parser.shapes import RectShape
from svg2pptx.parser.svg_parser import GroupElement, SVGParser, TextElement
from svg2pptx.pptx_writer.freeform import create_freeform
from svg2pptx.pptx_writer.shapes import create_shape
from svg2pptx.pptx_writer.text import create_text
import tinycss2


_THEME_SLOTS = {
    "dk1": "--dark-1",
    "lt1": "--light-1",
    "dk2": "--dark-2",
    "lt2": "--light-2",
    **{f"accent{i}": f"--accent-{i}" for i in range(1, 7)},
    "hlink": "--hyperlink",
    "folHlink": "--followed-hyperlink",
}
_STYLE_PROPERTIES = {
    "color", "display", "fill", "fill-opacity", "stroke", "stroke-width", "stroke-opacity",
    "opacity", "font-family", "font-size", "font-weight", "text-anchor", "stop-color", "rx", "ry",
}
_DISCARD_TAGS = {"style", "animate", "animateMotion", "animateTransform", "set", "discard"}
_FONT_SLOTS = {"latin": "lt", "ea": "ea", "cs": "cs"}
# svg2pptx uses a shared gradient registry while parsing.
_CONVERTER_LOCK = Lock()


def _slide_themes(slide):
    layout = slide.slide_layout
    for part, relationship in (
        (layout.slide_master.part, RT.THEME),
        (layout.part, RT.THEME_OVERRIDE),
        (slide.part, RT.THEME_OVERRIDE),
    ):
        try:
            theme_part = part.part_related_by(relationship)
        except KeyError:
            continue
        yield etree.fromstring(theme_part.blob, parser=etree.XMLParser(resolve_entities=False))


def _theme_variables(themes):
    palette = {}
    for theme in themes:
        scheme = theme.find(f".//{qn('a:clrScheme')}")
        if scheme is None:
            continue
        for slot, variable in _THEME_SLOTS.items():
            entry = scheme.find(qn(f"a:{slot}"))
            if entry is None or not len(entry):
                continue
            color = entry[0]
            rgb = color.get("lastClr" if color.tag == qn("a:sysClr") else "val", "")
            if re.fullmatch(r"[0-9a-fA-F]{6}", rgb):
                palette[variable] = tinycss2.parse_component_value_list(f"#{rgb}")
    return palette


def _typefaces(properties):
    return {
        slot: typeface
        for slot in _FONT_SLOTS
        if (font := properties.find(qn(f"a:{slot}"))) is not None
        and (typeface := font.get("typeface"))
    }


def _body_typefaces(slide, placeholder, themes):
    theme_fonts = {}
    for theme in themes:
        for collection, prefix in (("majorFont", "mj"), ("minorFont", "mn")):
            fonts = theme.find(f".//{qn('a:fontScheme')}/{qn(f'a:{collection}')}")
            if fonts is None:
                continue
            typefaces = _typefaces(fonts)
            for slot, suffix in _FONT_SLOTS.items():
                reference = f"+{prefix}-{suffix}"
                # A blank theme typeface can use supplemental fonts for the run's script.
                theme_fonts[reference] = typefaces.get(slot, reference)

    body_fonts = {
        slot: reference
        for slot, suffix in _FONT_SLOTS.items()
        if (reference := f"+mn-{suffix}") in theme_fonts
    }
    layout = slide.slide_layout
    master = layout.slide_master
    defaults = master._element.xpath(
        "./p:txStyles/p:bodyStyle/a:defPPr/a:defRPr | ./p:txStyles/p:bodyStyle/a:lvl1pPr/a:defRPr"
    )
    layout_placeholder = None
    if placeholder is not None:
        layout_placeholder = layout.placeholders.get(placeholder.placeholder_format.idx)
    for shape in (master.placeholders.get(PP_PLACEHOLDER.BODY), layout_placeholder, placeholder):
        if shape is not None:
            defaults.extend(shape._element.xpath(
                "./p:txBody/a:lstStyle/a:defPPr/a:defRPr | ./p:txBody/a:lstStyle/a:lvl1pPr/a:defRPr"
                " | ./p:txBody/a:p[1]/a:pPr/a:defRPr"
            ))
    for properties in defaults:
        body_fonts.update(_typefaces(properties))
    return {slot: theme_fonts.get(typeface, typeface) for slot, typeface in body_fonts.items()}


def _declarations(css):
    return [
        item for item in tinycss2.parse_declaration_list(css, skip_comments=True, skip_whitespace=True)
        if item.type == "declaration"
    ]


def _style_matcher(root):
    matcher = Matcher()
    for style in root.iter("{*}style"):
        rules = tinycss2.parse_stylesheet(style.text or "", skip_comments=True, skip_whitespace=True)
        for rule in rules:
            if rule.type != "qualified-rule":
                continue
            try:
                selectors = compile_selector_list(rule.prelude)
            except SelectorError:
                continue
            declarations = _declarations(rule.content)
            for selector in selectors:
                matcher.add_selector(selector, declarations)
    return matcher


def _resolve_value(tokens, variables, seen=frozenset()):
    parts = []
    for token in tokens:
        if token.type != "function":
            parts.append(token.serialize())
            continue
        if token.lower_name != "var":
            inner = _resolve_value(token.arguments, variables, seen)
            if inner is None:
                return None
            parts.append(f"{token.name}({inner})")
            continue

        comma = next(
            (index for index, item in enumerate(token.arguments) if item == ","), len(token.arguments)
        )
        name = tinycss2.serialize(token.arguments[:comma]).strip()
        value = None
        if name in variables and name not in seen:
            value = _resolve_value(variables[name], variables, seen | {name})
        if value is None and comma < len(token.arguments):
            value = _resolve_value(token.arguments[comma + 1:], variables, seen)
        if value is None:
            return None
        parts.append(value)
    return "".join(parts).strip()


def _svg_length(value, reference, font_size):
    try:
        length = parse_length(value, reference, font_size)
    except ValueError:
        return None
    return length if isfinite(length) and length >= 0 else None


def _inline_static_styles(root, theme, viewport):
    matcher = _style_matcher(root)
    computed = {}
    for wrapper in ElementWrapper.from_xml_root(root).iter_subtree():
        element = wrapper.etree_element
        declarations = [
            item for _, _, pseudo, items in matcher.match(wrapper) if pseudo is None for item in items
        ]
        declarations.extend(_declarations(element.get("style", "")))
        cascade = {
            item.name if item.name.startswith("--") else item.lower_name: item.value
            for item in sorted(declarations, key=lambda item: item.important)
        }

        inherited, parent_color, parent_size, _ = computed.get(wrapper.parent, ({}, "#000000", 16, {}))
        custom = {name: value for name, value in cascade.items() if name.startswith("--")}
        variables = inherited | custom | theme
        resolved = inherited.copy()
        for name, tokens in custom.items():
            value = _resolve_value(tokens, variables, {name})
            if value is None:
                resolved.pop(name, None)
            else:
                resolved[name] = tinycss2.parse_component_value_list(value)
        resolved.update(theme)

        values = {}
        for name in _STYLE_PROPERTIES:
            tokens = cascade.get(name)
            if tokens is None and name in element.attrib:
                tokens = tinycss2.parse_component_value_list(element.get(name))
            if tokens is not None:
                values[name] = _resolve_value(tokens, resolved)
        color = values.pop("color", None) or parent_color
        if color.lower() in {"inherit", "currentcolor", "unset"}:
            color = parent_color

        size = parent_size
        if "font-size" in values:
            value = values["font-size"]
            parsed_size = _svg_length(value, parent_size, parent_size) if value else None
            if parsed_size is not None:
                size = parsed_size
            values["font-size"] = f"{size:.12f}"
        elif wrapper.parent is None:
            values["font-size"] = f"{size:.12f}"

        if wrapper.local_name == "rect" and ("rx" in values or "ry" in values):
            rx = _svg_length(values.get("rx"), viewport[0], size) if values.get("rx") else None
            ry = _svg_length(values.get("ry"), viewport[1], size) if values.get("ry") else None
            rx, ry = (ry if rx is None else rx), (rx if ry is None else ry)
            if not rx or not ry:
                rx = ry = 0
            values.update(rx=f"{rx:.12f}", ry=f"{ry:.12f}")

        computed[wrapper] = resolved, color, size, values

    for wrapper, (_, color, _, values) in computed.items():
        element = wrapper.etree_element
        discard = wrapper.local_name in _DISCARD_TAGS or values.get("display") == "none"
        if wrapper.parent is not None and discard:
            element.getparent().remove(element)
            continue
        element.attrib.pop("style", None)
        for name, value in values.items():
            if value is None or value.lower() == "inherit":
                element.attrib.pop(name, None)
                continue
            if value.lower() == "currentcolor":
                value = color
            if name == "font-family":
                value = value.split(",", 1)[0].strip().strip("\"'")
            if name in {"opacity", "stroke-opacity"} and value.endswith("%"):
                try:
                    value = str(float(value[:-1]) / 100)
                except ValueError:
                    pass
            element.set(name, value)

    if "fill" not in root.attrib:
        root.set("fill", "#000000")


def _apply_typefaces(run, typefaces):
    properties = run._r.get_or_add_rPr()
    for slot in _FONT_SLOTS:
        if slot not in typefaces:
            continue
        tag = f"a:{slot}"
        font = properties.find(qn(tag))
        if font is None:
            font = OxmlElement(tag)
            properties.append(font)
        font.set("typeface", typefaces[slot])


def _apply_corner_radii(shape, rectangle):
    rx = min(rectangle.rx, rectangle.width / 2)
    ry = min(rectangle.ry, rectangle.height / 2)
    if rx <= 0 or ry <= 0:
        return
    if rx == ry:
        shape.adjustments[0] = rx / min(rectangle.width, rectangle.height)
        return

    # Draw four elliptical quarter arcs when the radii differ.
    width, height = int(shape.width), int(shape.height)
    x = round(width * rx / rectangle.width)
    y = round(height * ry / rectangle.height)
    geometry = parse_xml(f"""
        <a:custGeom {nsdecls('a')}>
          <a:pathLst><a:path w="{width}" h="{height}">
            <a:moveTo><a:pt x="{x}" y="0"/></a:moveTo>
            <a:lnTo><a:pt x="{width - x}" y="0"/></a:lnTo>
            <a:arcTo wR="{x}" hR="{y}" stAng="16200000" swAng="5400000"/>
            <a:lnTo><a:pt x="{width}" y="{height - y}"/></a:lnTo>
            <a:arcTo wR="{x}" hR="{y}" stAng="0" swAng="5400000"/>
            <a:lnTo><a:pt x="{x}" y="{height}"/></a:lnTo>
            <a:arcTo wR="{x}" hR="{y}" stAng="5400000" swAng="5400000"/>
            <a:lnTo><a:pt x="0" y="{y}"/></a:lnTo>
            <a:arcTo wR="{x}" hR="{y}" stAng="10800000" swAng="5400000"/>
            <a:close/>
          </a:path></a:pathLst>
        </a:custGeom>
    """)
    properties = shape._element.spPr
    properties.replace(properties.find(qn("a:prstGeom")), geometry)


def _add_shapes(shapes, elements, x, y, scale, typefaces):
    for element in elements:
        if isinstance(element, GroupElement):
            _add_shapes(shapes, element.children, x, y, scale, typefaces)
            continue
        if isinstance(element, TextElement):
            if element.style.font_size == 0:
                continue
            text_box = create_text(shapes, element, x, y, scale)
            if text_box is not None:
                run = text_box.text_frame.paragraphs[0].runs[0]
                # PowerPoint stores size in points, while SVG geometry uses CSS pixels.
                run.font.size = Emu(max(Pt(1), px_to_emu(element.style.font_size * scale)))
                _apply_typefaces(run, typefaces)
            continue

        write_shape = create_freeform if isinstance(element, PathShape) else create_shape
        shape = write_shape(shapes, element, x, y, scale)
        if shape is None:
            continue
        if isinstance(element, RectShape):
            _apply_corner_radii(shape, element)

        style = element.style
        opacity = style.effective_stroke_opacity
        if style.stroke == "none" or style.stroke_width <= 0 or opacity <= 0:
            shape.line.fill.background()
        elif opacity < 1:
            # svg2pptx applies the stroke RGB but omits its opacity.
            color = shape._element.spPr.find(f"{qn('a:ln')}/{qn('a:solidFill')}/{qn('a:srgbClr')}")
            if color is not None:
                alpha = OxmlElement("a:alpha")
                alpha.set("val", str(round(opacity * 100_000)))
                color.append(alpha)


@dataclass
class SvgDrawing:
    content: str
    width: float
    height: float
    typefaces: dict[str, str]

    def add_to_slide(self, slide, *, left, top, width, height):
        count = len(slide.shapes)
        scale = min(width / px_to_emu(self.width), height / px_to_emu(self.height))
        try:
            with _CONVERTER_LOCK:
                svg = SVGParser().parse_string(self.content)
            x = px_to_emu(svg.offset_x * scale)
            y = px_to_emu(svg.offset_y * scale)
            _add_shapes(
                slide.shapes, svg.elements, x, y, scale * (svg.scale_x + svg.scale_y) / 2,
                self.typefaces,
            )
            shapes = list(slide.shapes)[count:]
            if not shapes:
                raise ValueError("the SVG has no convertible shapes")
            group = slide.shapes.add_group_shape(shapes)
            group.left, group.top, group.width, group.height = left, top, width, height
            # Make the group's editing bounds match the SVG viewport, including empty margins.
            group._element.chOff.x = group._element.chOff.y = 0
            group._element.chExt.cx, group._element.chExt.cy = width, height
            return group
        except Exception:
            for shape in list(slide.shapes)[count:]:
                element = shape._element
                element.getparent().remove(element)
            raise


def prepare_svg(path, slide, *, placeholder=None):
    root = etree.parse(path, parser=etree.XMLParser(resolve_entities=False)).getroot()
    if root.tag not in {"svg", "{http://www.w3.org/2000/svg}svg"}:
        raise ValueError("expected an SVG root element")

    viewbox = parse_viewbox(root.get("viewBox")) if root.get("viewBox") else None
    natural_width, natural_height = viewbox[2:] if viewbox else (300, 150)
    width = parse_length(root.get("width", str(natural_width)), natural_width)
    height = parse_length(root.get("height", str(natural_height)), natural_height)
    if not all(isfinite(size) and size > 0 for size in (width, height, natural_width, natural_height)):
        raise ValueError("SVG dimensions must be positive and finite")
    if viewbox:
        # svg2pptx averages unequal axis scales. Expand the viewBox for a centered, uniform fit.
        scale = min(width / natural_width, height / natural_height)
        frame_width, frame_height = width / scale, height / scale
        x = viewbox[0] - (frame_width - natural_width) / 2
        y = viewbox[1] - (frame_height - natural_height) / 2
        root.set("viewBox", f"{x} {y} {frame_width} {frame_height}")
    root.set("width", f"{width:.12f}")
    root.set("height", f"{height:.12f}")
    themes = tuple(_slide_themes(slide))
    _inline_static_styles(root, _theme_variables(themes), (natural_width, natural_height))
    return SvgDrawing(
        etree.tostring(root, encoding="unicode"), width, height,
        _body_typefaces(slide, placeholder, themes),
    )
