from __future__ import annotations

import ast
import re
import socket
import unicodedata
from collections.abc import Callable
from email import message_from_bytes
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from mailferret.content import hoisting
from mailferret.content import html as html_module
from mailferret.content.css import CANVAS_TEXT, INHERITED
from mailferret.content.html import (
    NOTE_COMMENTS,
    NOTE_FORMAT,
    NOTE_HIDDEN,
    NOTE_LIMIT_BODY,
    NOTE_LIMIT_DEADLINE,
    NOTE_LIMIT_PART,
    NOTE_NESTING,
    NOTE_PARSE_FAILED,
    NOTE_STRUCTURE,
    html_to_text,
    strip_body_text,
)
from mailferret.content.invisible import clean_text, strip_format, strip_invisible
from mailferret.limits import MAX_VAR_CUSTOM_PROPERTIES, Limits
from tests.fixtures import corpus
from tests.unit.content.timing import assert_scales_linearly, cpu_budget

FIXTURES = {f.name: f for f in corpus.committed()}
CANARY = corpus.CANARY
ZWSP, RLO, PDF, ISOLATE = (chr(c) for c in (0x200B, 0x202E, 0x202C, 0x2066))
HANGUL_FILLER, GRAPHEME_JOINER, TAG_A = chr(0x3164), chr(0x034F), chr(0xE0041)
REPLACEMENT, NUL, SURROGATE, EMOJI = chr(0xFFFD), chr(0), chr(0xD800), chr(0x1F600)
NONCHARS = chr(0xFFFE) + chr(0xFFFF)
FUZZ = settings(max_examples=200, deadline=None)


def _text(html: str, **kwargs: Any) -> str:
    return html_to_text(html, **kwargs).text


def _body(name: str) -> tuple[bytes, str]:
    message = message_from_bytes(FIXTURES[name].raw)
    payload = message.get_payload(decode=True)
    assert isinstance(payload, bytes)
    return payload, message.get_content_charset() or "utf-8"


def _is_format(char: str) -> bool:
    return unicodedata.category(char) == "Cf"


def _vector(name: str) -> str:
    template = {**HIDDEN_VECTORS, **INHERITED_HIDDEN_VECTORS}[name]
    return template.replace("{c}", CANARY).replace("{{", "{").replace("}}", "}")


# --- hidden content (T-04) -------------------------------------------------------------------


def _wide_spacing(size: str, spacing: str) -> str:
    return f'<div style="font-size:{size};{spacing}"><p style="font-size:14px">{{c}} x</p></div>'


HIDDEN_VECTORS = {
    "display": '<span style="display:none">{c}</span>',
    "display_case_space": '<span style="DISPLAY : None !important">{c}</span>',
    "display_comment": '<span style="display/**/:/**/none">{c}</span>',
    "display_escape": '<span style="d\\69splay:none">{c}</span>',
    "display_entity": '<span style="display&#58;none">{c}</span>',
    "visibility": '<span style="visibility:hidden">{c}</span>',
    "collapse": '<span style="visibility:collapse">{c}</span>',
    "font_size": '<span style="font-size:0">{c}</span>',
    "font_size_unit": '<span style="font-size:0px">{c}</span>',
    "font_size_one_px": '<span style="font-size:1px">{c}</span>',
    "opacity": '<span style="opacity:0">{c}</span>',
    "white_on_white": '<span style="color:#fff;background:#ffffff">{c}</span>',
    "white_default": '<span style="color:white">{c}</span>',
    "rgb_on_same": '<span style="color:rgb(1,2,3);background-color:#010203">{c}</span>',
    "transparent": '<span style="color:transparent">{c}</span>',
    "alpha_zero": '<span style="color:rgba(0,0,0,0)">{c}</span>',
    "font_attr": '<table bgcolor="#fff"><tr><td><font color="#FFFFFF">{c}</font></td></tr></table>',
    "hsl_comma": '<span style="color:hsl(0,0%,100%);background:#fff">{c}</span>',
    "hsl_modern": '<span style="color:hsl(0 0% 100% / 1);background:white">{c}</span>',
    "hsl_angle_unit": '<span style="color:hsl(0.5turn 100% 50%);background:#0ff">{c}</span>',
    "hsl_percent_alpha": '<span style="color:hsla(0,0%,0%,0%)">{c}</span>',
    "hwb_white": '<span style="color:hwb(0 100% 0%);background:#fff">{c}</span>',
    "hwb_black": '<span style="color:hwb(90 0% 100%);background:#000">{c}</span>',
    "named_late": '<span style="color:navy;background:#000080">{c}</span>',
    "named_ivory": '<span style="color:ivory;background:#fffff0">{c}</span>',
    "named_grey_spelling": '<span style="color:lightgrey;background:#d3d3d3">{c}</span>',
    "named_both": '<span style="color:snow;background:snow">{c}</span>',
    "rgb_over_range": '<span style="color:rgb(999,999,999);background:#fff">{c}</span>',
    "rgb_percent_half": '<span style="color:rgb(50%,50%,50%);background:#808080">{c}</span>',
    "rgb_tiny_alpha": '<span style="color:rgba(0,0,0,0.001)">{c}</span>',
    "rgb_percent_alpha_zero": '<span style="color:rgb(0 0 0 / 0%)">{c}</span>',
    "color_unevaluated_oklch": '<span style="color:oklch(1 0 0);background:#fff">{c}</span>',
    "color_unevaluated_lab": '<span style="color:lab(100 0 0)">{c}</span>',
    "color_function": '<span style="color:color(srgb 1 1 1)">{c}</span>',
    "color_mix": '<span style="color:color-mix(in srgb, white, white)">{c}</span>',
    "color_light_dark": '<span style="color:light-dark(#fff, #fff);background:#fff">{c}</span>',
    "color_system": '<span style="color:Canvas;background:white">{c}</span>',
    "color_relative": '<span style="color:rgb(from white r g b);background:#fff">{c}</span>',
    "color_malformed_hex": '<span style="color:#fffff;background:#fff">{c}</span>',
    "color_garbage": '<span style="color:notacolor">{c}</span>',
    "color_calc_channel": '<span style="color:rgb(calc(255) 255 255);background:#fff">{c}</span>',
    "color_variable": '<span style="--w:#fff;color:var(--w);background:#fff">{c}</span>',
    "color_variable_unresolved": '<span style="color:var(--x)">{c}</span>',
    "background_variable": '<span style="background:var(--b, #000);color:#000">{c}</span>',
    "background_unevaluated": '<span style="background:oklch(0 0 0);color:#000">{c}</span>',
    "background_color_unevaluated": (
        '<span style="background-color:color-mix(in srgb, #000, #000);color:#000">{c}</span>'
    ),
    "background_shorthand_unknown_token": (
        '<span style="background:#fff foo(1);color:#fff">{c}</span>'
    ),
    "background_currentcolor": '<span style="background:currentcolor">{c}</span>',
    "background_gradient_unevaluated": (
        '<span style="background:linear-gradient(oklch(1 0 0),oklch(1 0 0));color:#fff">{c}</span>'
    ),
    "background_gradient_variable": (
        '<span style="background:linear-gradient(var(--a),#fff);color:#fff">{c}</span>'
    ),
    "color_unevaluated_in_sheet": "<style>.h{{color:oklch(1 0 0)}}</style><b class=h>{c}</b>",
    "color_unevaluated_important": '<span style="color:oklch(1 0 0) !important">{c}</span>',
    "color_unevaluated_after_known": '<span style="color:#000;color:oklch(1 0 0)">{c}</span>',
    "legacy_hashless": (
        '<table bgcolor="ffffff"><tr><td><font color="ffffff">{c}</font></td></tr></table>'
    ),
    "legacy_garbage": (
        '<table bgcolor="#c00000"><tr><td><font color="chucknorris">{c}</font></td></tr></table>'
    ),
    "legacy_named": (
        '<table bgcolor="Navy"><tr><td><font color="#000080">{c}</font></td></tr></table>'
    ),
    "legacy_css_name_in_attribute": (
        '<table bgcolor="#fffff0"><tr><td><font color="ivory">{c}</font></td></tr></table>'
    ),
    "offset_cm": '<span style="position:absolute;left:-30cm">{c}</span>',
    "offset_inch": '<span style="position:absolute;left:-11in">{c}</span>',
    "offset_pica_quarter": '<span style="position:absolute;top:-2400q">{c}</span>',
    "offset_em": '<span style="position:absolute;left:-63em">{c}</span>',
    "offset_rem": '<span style="position:absolute;left:-63rem">{c}</span>',
    "offset_ex": '<span style="position:absolute;left:-1000ex">{c}</span>',
    "offset_percent": '<span style="position:absolute;left:-400%">{c}</span>',
    "offset_viewport": '<span style="position:absolute;left:-400vw">{c}</span>',
    "offset_viewport_height": '<span style="position:absolute;top:-400vh">{c}</span>',
    "offset_vmin": '<span style="position:absolute;left:-400vmin">{c}</span>',
    "offset_dynamic_viewport": '<span style="position:absolute;left:-400dvw">{c}</span>',
    "offset_unknown_unit": '<span style="position:absolute;left:-9999foo">{c}</span>',
    "offset_calc_percent": '<span style="position:absolute;left:calc(-400%)">{c}</span>',
    "offset_calc_viewport": '<span style="position:absolute;left:calc(-99vw * 99)">{c}</span>',
    "offset_calc_mixed": '<span style="position:absolute;left:calc(-100% - 1000px)">{c}</span>',
    "offset_positive": '<span style="position:absolute;left:9999px">{c}</span>',
    "offset_positive_right": '<span style="position:absolute;right:99999px">{c}</span>',
    "offset_positive_top_em": '<span style="position:absolute;top:101em">{c}</span>',
    "offset_positive_calc": '<span style="position:absolute;left:calc(9999px)">{c}</span>',
    "offset_margin_top": '<div style="margin-top:-9999px">{c}</div>',
    "offset_margin_shorthand": '<div style="margin:-9999px">{c}</div>',
    "offset_margin_shorthand_fourth": '<div style="margin:0 0 0 -9999px">{c}</div>',
    "offset_margin_inline": '<div style="margin-inline-start:-9999px">{c}</div>',
    "offset_inset": '<div style="position:absolute;inset:-9999px">{c}</div>',
    "offset_inset_inline": ('<div style="position:absolute;inset-inline-start:-9999px">{c}</div>'),
    "offset_inset_block": '<div style="position:absolute;inset-block-start:-9999px">{c}</div>',
    "offset_translate_property": '<div style="translate:-9999px">{c}</div>',
    "offset_text_indent_em": '<p style="text-indent:-100em">{c}</p>',
    "offset_text_indent_positive": '<p style="text-indent:9999px">{c}</p>',
    "transform_translate_x": '<div style="transform:translateX(-9999px)">{c}</div>',
    "transform_translate": '<div style="transform:translate(-9999px, 0)">{c}</div>',
    "transform_translate3d": '<div style="transform:translate3d(0,-9999px,0)">{c}</div>',
    "transform_translate_viewport": '<div style="transform:translateX(-400vw)">{c}</div>',
    "transform_scale_zero": '<div style="transform:scale(0)">{c}</div>',
    "transform_scale_pair": '<div style="transform:scale(0,0)">{c}</div>',
    "transform_scale_x": '<div style="transform:scaleX(0)">{c}</div>',
    "transform_scale_y_tiny": '<div style="transform:scaleY(0.001)">{c}</div>',
    "transform_scale3d": '<div style="transform:scale3d(0,0,1)">{c}</div>',
    "transform_scale_percent": '<div style="transform:scale(0%)">{c}</div>',
    "transform_scale_calc": '<div style="transform:scale(calc(0))">{c}</div>',
    "transform_after_other": '<div style="transform:rotate(1deg) scale(0)">{c}</div>',
    "transform_matrix_zero": '<div style="transform:matrix(0,0,0,0,0,0)">{c}</div>',
    "transform_matrix_offset": '<div style="transform:matrix(1,0,0,1,-9999,0)">{c}</div>',
    "transform_matrix_flat": '<div style="transform:matrix(1,0,0,0,0,0)">{c}</div>',
    "transform_matrix3d": (
        '<div style="transform:matrix3d(0,0,0,0, 0,0,0,0, 0,0,1,0, 0,0,0,1)">{c}</div>'
    ),
    "transform_matrix3d_short": '<div style="transform:matrix3d(1,0,0,1)">{c}</div>',
    "transform_unknown_function": '<div style="transform:squash(1)">{c}</div>',
    "transform_variable": '<div style="transform:scale(var(--s))">{c}</div>',
    "transform_vendor_property": '<div style="-webkit-transform:scale(0)">{c}</div>',
    "transform_vendor_function": '<div style="transform:-webkit-scale(0)">{c}</div>',
    "scale_property": '<div style="scale:0">{c}</div>',
    "scale_property_pair": '<div style="scale:0 1">{c}</div>',
    "clip_rect_zero": '<div style="position:absolute;clip:rect(0,0,0,0)">{c}</div>',
    "clip_rect_one_px": '<div style="position:absolute;clip:rect(1px,1px,1px,1px)">{c}</div>',
    "clip_rect_spaces": '<div style="position:absolute;clip:rect(0 0 0 0)">{c}</div>',
    "clip_variable": '<div style="clip:var(--c)">{c}</div>',
    "clip_path_inset_half": '<div style="clip-path:inset(50%)">{c}</div>',
    "clip_path_inset_sides": '<div style="clip-path:inset(0 100% 0 0)">{c}</div>',
    "clip_path_circle": '<div style="clip-path:circle(0)">{c}</div>',
    "clip_path_polygon": '<div style="clip-path:polygon(0 0)">{c}</div>',
    "clip_path_url": '<div style="clip-path:url(#c)">{c}</div>',
    "clip_path_vendor": '<div style="-webkit-clip-path:inset(100%)">{c}</div>',
    "content_visibility": '<div style="content-visibility:hidden">{c}</div>',
    "content_visibility_variable": '<div style="content-visibility:var(--v)">{c}</div>',
    "zero_box_scroll": '<div style="height:0;overflow:scroll">{c}</div>',
    "zero_box_auto": '<div style="height:0;overflow:auto">{c}</div>',
    "zero_box_overlay": '<div style="height:0;overflow:overlay">{c}</div>',
    "zero_box_unknown_overflow": '<div style="height:0;overflow:bogus">{c}</div>',
    "zero_box_inherit_overflow": '<div style="height:0;overflow:inherit">{c}</div>',
    "zero_box_one_px": '<div style="height:1px;overflow:hidden">{c}</div>',
    "zero_box_fraction": '<div style="width:0.5px;overflow:hidden">{c}</div>',
    "zero_box_em": '<div style="max-height:0.01em;overflow:hidden">{c}</div>',
    "zero_box_point": '<div style="height:1pt;overflow:hidden">{c}</div>',
    "zero_box_logical": '<div style="block-size:0;overflow:hidden">{c}</div>',
    "zero_box_max_inline": '<div style="max-inline-size:0;overflow:clip">{c}</div>',
    "zero_box_overflow_axis": '<div style="height:0;overflow-y:auto">{c}</div>',
    "relative_size_em": '<span style="font-size:0.01em">{c}</span>',
    "relative_size_rem": '<span style="font-size:0.05rem">{c}</span>',
    "relative_size_percent": '<span style="font-size:1%">{c}</span>',
    "relative_size_ex": '<span style="font-size:0.01ex">{c}</span>',
    "relative_size_viewport": '<span style="font-size:0.01vw">{c}</span>',
    "math_min_viewport": '<span style="font-size:min(100px,.1vw)">{c}</span>',
    "math_min_viewport_large": '<span style="font-size:min(100px,5vw)">{c}</span>',
    "math_min_viewport_first": '<span style="font-size:min(.1vw,100px)">{c}</span>',
    "math_min_em_viewport": '<span style="font-size:min(1em,100px,.1vw)">{c}</span>',
    "math_min_viewport_vendor": '<span style="font-size:-webkit-min(100px,.1vw)">{c}</span>',
    "math_min_container": '<span style="font-size:min(100px,.1cqw)">{c}</span>',
    "math_min_dynamic_viewport": '<span style="font-size:min(100px,.1dvmin)">{c}</span>',
    "math_min_line_height": '<span style="font-size:min(100px,.1lh)">{c}</span>',
    "math_min_cap": '<span style="font-size:min(100px,1cap)">{c}</span>',
    "math_min_unknown_unit": '<span style="font-size:min(100px,1foo)">{c}</span>',
    "math_min_nested": '<span style="font-size:calc(min(100px,.1vw))">{c}</span>',
    "math_clamp_viewport_minimum": '<span style="font-size:clamp(.1vw,4vw,32px)">{c}</span>',
    "math_calc_minus_viewport": '<span style="font-size:calc(14px - 1vw)">{c}</span>',
    "math_max_negated": '<span style="font-size:calc(-1 * max(14px,1vw))">{c}</span>',
    "math_max_subtracted": '<span style="font-size:calc(14px - max(14px,1vw))">{c}</span>',
    "math_min_of_max": '<span style="font-size:min(max(14px,1vw),.1vw)">{c}</span>',
    "math_clamp_viewport": '<span style="font-size:clamp(7px,2vw,18px)">{c}</span>',
    "math_clamp_viewport_bounds": '<span style="font-size:clamp(1rem,4vw,2rem)">{c}</span>',
    "math_clamp_vendor": '<span style="font-size:-webkit-clamp(14px,2vw,18px)">{c}</span>',
    "math_clamp_nested": '<span style="font-size:calc(clamp(14px,2vw,18px))">{c}</span>',
    "math_clamp_unknown_unit": '<span style="font-size:clamp(14px,2vw,20foo)">{c}</span>',
    "math_clamp_calc_em_child": (
        '<div style="font-size:clamp(8px,100vw,100vw)">'
        '<div style="font-size:calc(1em);letter-spacing:.1em">'
        '<p style="font-size:14px">{c}</p></div></div>'
    ),
    "math_clamp_calc_percent_child": (
        '<div style="font-size:clamp(8px,100vw,100vw)">'
        '<div style="font-size:calc(100%);letter-spacing:.1em">'
        '<p style="font-size:14px">{c}</p></div></div>'
    ),
    "math_clamp_max_em_child": (
        '<div style="font-size:clamp(8px,100vw,100vw)">'
        '<div style="font-size:max(1em,1px);letter-spacing:.1em">'
        '<p style="font-size:14px">{c}</p></div></div>'
    ),
    "math_clamp_calc_em_child_words": (
        '<div style="font-size:clamp(8px,100vw,100vw)">'
        '<div style="font-size:calc(1em);word-spacing:1.9em">'
        '<p style="font-size:14px">{c} x</p></div></div>'
    ),
    "math_clamp_child_clamp": (
        '<div style="font-size:clamp(8px,100vw,100vw);letter-spacing:.1em">'
        '<p style="font-size:clamp(14px,2vw,3vw)">{c}</p></div>'
    ),
    "math_clamp_child_clamp_1000": (
        '<div style="font-size:clamp(8px,100vw,1000px);letter-spacing:.9em">'
        '<p style="font-size:clamp(14px,2vw,3vw)">{c}</p></div>'
    ),
    "math_clamp_em_math": (
        '<div style="font-size:clamp(8px,4vw,40px)">'
        '<p style="font-size:min(20px,17px - 1em)">{c}</p></div>'
    ),
    "math_clamp_percent_math": (
        '<div style="font-size:clamp(8px,4vw,40px)">'
        '<p style="font-size:calc(40px - 100%)">{c}</p></div>'
    ),
    "math_clamp_math_child_spacing": (
        '<div style="font-size:clamp(8px,10vw,100px)">'
        '<div style="font-size:min(1em,500px);letter-spacing:.9em">'
        '<p style="font-size:14px">{c}</p></div></div>'
    ),
    "math_clamp_two_clamps": (
        '<div style="font-size:clamp(8px,100vw,1000px);letter-spacing:.9em">'
        '<div style="font-size:10px">'
        '<p style="font-size:clamp(8px,.1vw,1000px)">{c}</p></div></div>'
    ),
    "math_clamp_unknown_unit_maximum": (
        '<p style="font-size:2px;font-size:clamp(14px,2vw,20foo);transform:scale(.6)">{c}</p>'
    ),
    "math_clamp_var_in_sheet": (
        "<style>p{{font-size:var(--x,clamp(14px,2vw,18px))}}</style>"
        '<p style="font-size:2px;transform:scale(.6)">{c}</p>'
    ),
    "math_clamp_svg_attribute": (
        '<div style="font-size:2px;transform:scale(.6)"><svg>'
        '<text font-size="clamp(14px,2vw,18px)">{c}</text></svg></div>'
    ),
    "math_clamp_svg_attribute_escape": (
        '<div style="font-size:2px;transform:scale(.6)"><svg>'
        '<text font-size="clamp(14px,\32vw,18px)">{c}</text></svg></div>'
    ),
    "math_clamp_svg_attribute_no_break_space": (
        '<div style="font-size:2px;transform:scale(.6)"><svg>'
        '<text font-size="clamp(14px,&nbsp;2vw,18px)">{c}</text></svg></div>'
    ),
    "math_clamp_small_minimum_unit": (
        '<p style="font-size:2px;font-size:clamp(7px,2vw,18px);transform:scale(.6)">{c}</p>'
    ),
    "math_clamp_root_unit_maximum": (
        '<p style="font-size:2px;font-size:clamp(14px,2vw,1.5em);transform:scale(.6)">{c}</p>'
    ),
    "math_clamp_fullwidth_digits": (
        '<p style="font-size:2px;font-size:clamp(\uff11\uff16px,'
        '4vw,32px);transform:scale(.6)">{c}</p>'
    ),
    "math_clamp_ex_letters": (
        '<div style="font-size:clamp(100px,2ex,200px);letter-spacing:.2em">'
        '<p style="font-size:14px">{c}</p></div>'
    ),
    "math_clamp_ex_letters_tight": (
        '<div style="font-size:clamp(100px,2ex,200px);letter-spacing:-.05em">'
        '<p style="font-size:14px">{c}</p></div>'
    ),
    "math_clamp_ex_math_below": (
        '<div style="font-size:8px"><div style="font-size:clamp(14px,2ex,20px)">'
        '<p style="font-size:min(20px,14.5px - 1em)">{c}</p></div></div>'
    ),
    "math_clamp_ex_minus_chain": (
        '<div style="font-size:4vw"><div style="font-size:clamp(8px,1ex - 500px,1000px)">'
        '<div style="font-size:.3em"><p style="font-size:.35em">{c}</p></div></div></div>'
    ),
    "math_clamp_ex_then_em_minus": (
        '<div style="font-size:4vw"><div style="font-size:clamp(8px,1ex,1000px)">'
        '<p style="font-size:min(20px,1em - 500px)">{c}</p></div></div>'
    ),
    "math_clamp_ic_spacing": (
        '<div style="font-size:clamp(14px,1ic,18px);letter-spacing:.9rem">'
        '<p style="font-size:14px">{c}</p></div>'
    ),
    "math_clamp_small_minimum_pt": '<span style="font-size:clamp(5pt,2vw,18pt)">{c}</span>',
    "math_clamp_small_minimum_calc": (
        '<span style="font-size:clamp(7px,calc(1vw + 8px),20px)">{c}</span>'
    ),
    "math_clamp_minimum_past_the_digits": (
        '<span style="font-size:clamp(1000000px,2vw,20px)">{c}</span>'
    ),
    "math_rejected_fallback_child": (
        '<div style="font-size:4px;font-size:clamp(16px,foo,20px)">'
        '<p style="font-size:.3em">{c}</p></div>'
    ),
    "math_rejected_sheet_child": (
        "<style>.a{{font-size:4px}}</style>"
        '<div class="a" style="font-size:clamp(16px,2deg,20px)">'
        '<p style="font-size:.3em">{c}</p></div>'
    ),
    "math_clamp_small_minimum_mm": '<span style="font-size:clamp(2mm,2vw,18px)">{c}</span>',
    "math_clamp_small_minimum_in": '<span style="font-size:clamp(0.083in,2vw,18px)">{c}</span>',
    "math_clamp_signed_minimum": '<span style="font-size:clamp(+14px,2vw,18px)">{c}</span>',
    "math_clamp_exponent_minimum": '<span style="font-size:clamp(14e0px,2vw,18px)">{c}</span>',
    "math_clamp_fullwidth_minimum": (
        '<span style="font-size:clamp(\uff11\uff14px,2vw,18px)">{c}</span>'
    ),
    "math_clamp_unclosed": '<span style="font-size:clamp(14px,2vw,18px">{c}</span>',
    "math_clamp_trailing_sum": '<span style="font-size:clamp(14px,2vw,18px)+0px">{c}</span>',
    "math_clamp_in_min": '<span style="font-size:min(clamp(14px,2vw,18px),30px)">{c}</span>',
    "math_clamp_small_minimum_calc_spacing": (
        '<div style="font-size:clamp(7px,calc(1vw + 8px),20px);letter-spacing:.05em">'
        '<p style="font-size:14px">{c}</p></div>'
    ),
    "math_clamp_math_maximum_infinite": (
        '<span style="font-size:clamp(14px,2vw,infinity * 1px)">{c}</span>'
    ),
    "math_max_viewport": '<span style="font-size:max(14px,1vw)">{c}</span>',
    "math_max_viewport_first": '<span style="font-size:max(1vw,14px,.1vw)">{c}</span>',
    "math_max_container_vendor": '<span style="font-size:-webkit-max(14px,1cqw)">{c}</span>',
    "math_min_of_max_viewport": '<span style="font-size:min(max(14px,1vw),100px)">{c}</span>',
    "math_max_viewport_shorthand": '<span style="font:max(14px,1vw) Arial">{c}</span>',
    "math_clamp_viewport_shorthand": '<span style="font:clamp(7px,2vw,18px) Arial">{c}</span>',
    "math_cascade_max_viewport": (
        '<p style="font-size:2px;font-size:max(14px,1vw);transform:scale(.6)">{c}</p>'
    ),
    "math_max_nan_beside_unknown": '<span style="font-size:max(14px,1vw*nan)">{c}</span>',
    "math_max_zero_infinity": ('<span style="font-size:max(14px,0*(1vw*infinity))">{c}</span>'),
    "math_max_infinity_beside_unknown": (
        '<span style="font-size:max(14px,1vw*infinity)">{c}</span>'
    ),
    "math_max_viewport_in_wide_parent_letters": (
        '<div style="font-size:50vw;letter-spacing:-.2em">'
        '<span style="font-size:max(14px,1vw)">{c}</span></div>'
    ),
    "math_max_viewport_in_wide_parent_letters_wide": (
        '<div style="font-size:50vw;letter-spacing:1em">'
        '<span style="font-size:max(14px,1vw)">{c}</span></div>'
    ),
    "math_max_viewport_in_wide_parent_words": (
        '<div style="font-size:50vw;word-spacing:2em">'
        '<span style="font-size:max(14px,1vw)">{c} x</span></div>'
    ),
    "math_infinite_ex_letters": _wide_spacing("min(1e999px,50ex)", "letter-spacing:.1em"),
    "math_infinite_ex_words": _wide_spacing("min(1e999px,50ex)", "word-spacing:2em"),
    "math_infinite_ch_letters": _wide_spacing(
        "min(calc(infinity*1px),50ch)", "letter-spacing:.1em"
    ),
    "math_infinite_ch_words": _wide_spacing("min(calc(infinity*1px),50ch)", "word-spacing:2em"),
    "math_infinite_lh_letters": _wide_spacing("min(1e999px,20lh)", "letter-spacing:.1em"),
    "math_infinite_lh_words": _wide_spacing("min(1e999px,20lh)", "word-spacing:2em"),
    "math_infinite_clamp_ex_letters": _wide_spacing(
        "clamp(1px,50ex,1e999px)", "letter-spacing:.1em"
    ),
    "math_infinite_clamp_ex_words": _wide_spacing("clamp(1px,50ex,1e999px)", "word-spacing:2em"),
    "math_infinite_vw_letters": _wide_spacing("min(1e999px,50vw)", "letter-spacing:.1em"),
    "math_infinite_vw_words": _wide_spacing("min(1e999px,50vw)", "word-spacing:2em"),
    "math_infinite_ex_letters_tight": _wide_spacing("min(1e999px,50ex)", "letter-spacing:-.1em"),
    "math_cascade_zero_foo": (
        '<p style="font-size:2px;font-size:max(14px,0foo);transform:scale(.6)">{c}</p>'
    ),
    "math_cascade_zero_deg": (
        '<p style="font-size:2px;font-size:max(14px,0deg);transform:scale(.6)">{c}</p>'
    ),
    "math_cascade_zero_sum_deg": (
        '<p style="font-size:2px;font-size:calc(14px + 0deg);transform:scale(.6)">{c}</p>'
    ),
    "math_cascade_zero_max_deg": (
        '<p style="font-size:2px;font-size:max(14px,0deg);transform:scale(.6)">{c}</p>'
    ),
    "math_cascade_zero_max_foo": (
        '<p style="font-size:2px;font-size:max(14px,0foo);transform:scale(.6)">{c}</p>'
    ),
    "math_min_unknown_word": '<span style="font-size:min(100px,foo)">{c}</span>',
    "math_infinite_calc_letters": _wide_spacing("calc(1e999px)", "letter-spacing:.1em"),
    "math_infinite_product_letters": _wide_spacing("calc(infinity*1px)", "letter-spacing:.1em"),
    "math_infinite_product_words": _wide_spacing("calc(infinity*1px)", "word-spacing:2em"),
    "math_unimplemented_letters": _wide_spacing("round(100px,1px)", "letter-spacing:.1em"),
    "math_unimplemented_letters_tight": _wide_spacing("round(100px,1px)", "letter-spacing:-.1em"),
    "math_unimplemented_in_min_words": _wide_spacing(
        "min(100px,round(100px,1px))", "word-spacing:2em"
    ),
    "math_max_infinite_floor": '<span style="font-size:max(1e999px,1vw)">{c}</span>',
    "math_max_infinity_floor": '<span style="font-size:max(calc(infinity * 1px),1vw)">{c}</span>',
    "math_max_spacing_unknown_size": (
        '<div style="font-size:max(14px,50vw);letter-spacing:.05em">'
        '<div style="font-size:10px">{c}</div></div>'
    ),
    "math_max_word_spacing_unknown_size": (
        '<div style="font-size:max(14px,50vw);word-spacing:.1em">'
        '<div style="font-size:10px">{c}</div></div>'
    ),
    "math_cascade_bare_number": (
        '<p style="font-size:2px;font-size:max(14,1vw);transform:scale(.6)">{c}</p>'
    ),
    "math_cascade_length_product": (
        '<p style="font-size:2px;font-size:max(14px*1px,1vw);transform:scale(.6)">{c}</p>'
    ),
    "math_cascade_unknown_unit": (
        '<p style="font-size:2px;font-size:max(14px,1foo);transform:scale(.6)">{c}</p>'
    ),
    "math_cascade_unknown_word": (
        '<p style="font-size:2px;font-size:max(14px,foo);transform:scale(.6)">{c}</p>'
    ),
    "math_cascade_angle": (
        '<p style="font-size:2px;font-size:max(14px,1deg);transform:scale(.6)">{c}</p>'
    ),
    "math_cascade_clamp_numbers": (
        '<p style="font-size:2px;font-size:clamp(14,1vw,20);transform:scale(.6)">{c}</p>'
    ),
    "math_min_shorthand": '<span style="font:min(100px,.1vw) Arial">{c}</span>',
    "relative_size_exponent": '<span style="font-size:1e-3ch">{c}</span>',
    "relative_size_shorthand": '<span style="font:0.01em/1 a">{c}</span>',
    "mso_hide_screen": '<div style="mso-hide:screen">{c}</div>',
    "noframes": "<noframes>{c}</noframes>",
    "noframes_markup": "<noframes><p>{c}</p></noframes>",
    "ruby_parenthesis": "<rp>{c}</rp>",
    "select_later_option": "<select><option></option><option>{c}</option></select>",
    "select_unselected_later": (
        "<select><option></option><option>{c}</option><option selected></option></select>"
    ),
    "select_text": "<select>{c}<option></option></select>",
    "select_in_group": (
        "<select><optgroup><option></option><option>{c}</option></optgroup></select>"
    ),
    "select_non_option_child": "<select><b>{c}</b><option></option></select>",
    "select_tail_of_a_rule": "<select><option></option><hr>{c}</select>",
    "select_optgroup_child": "<select><optgroup><b>{c}</b><option></option></optgroup></select>",
    "select_last_selected": (
        "<select><option selected>{c}</option><option selected></option></select>"
    ),
    "svg_tspan_alone": "<svg><tspan>{c}</tspan></svg>",
    "svg_textpath_alone": "<svg><textPath>{c}</textPath></svg>",
    "svg_foreign_unsized": "<svg><foreignObject><div>{c}</div></foreignObject></svg>",
    "svg_foreign_zero": (
        '<svg><foreignObject width="0" height="0"><div>{c}</div></foreignObject></svg>'
    ),
    "svg_foreign_width_only": (
        '<svg><foreignObject width="100"><div>{c}</div></foreignObject></svg>'
    ),
    "svg_foreign_zero_style": (
        '<svg><foreignObject width="100" height="100" style="height:0">'
        "<p>{c}</p></foreignObject></svg>"
    ),
    "svg_viewbox_scaled": (
        '<svg width="100" height="100" viewBox="0 0 10 10"><text transform="translate(5,5)">{c}'
        "</text></svg>"
    ),
    "svg_viewbox_offset": (
        '<svg width="10" height="10" viewBox="5 0 10 10"><text>{c}</text></svg>'
    ),
    "svg_viewbox_without_size": '<svg viewBox="0 0 100 20"><text>{c}</text></svg>',
    "svg_viewbox_percent_size": (
        '<svg width="100%" height="20" viewBox="0 0 100 20"><text>{c}</text></svg>'
    ),
    "svg_viewbox_malformed": '<svg width="10" height="10" viewBox="0 0 10"><text>{c}</text></svg>',
    "svg_foreign_object_empty_by_rule": (
        "<style>foreignobject{{height:0}}</style>"
        '<svg><foreignObject width="100" height="100"><p>{c}</p></foreignObject></svg>'
    ),
    "svg_empty_by_rule": (
        '<style>svg{{width:0}}</style><svg width="100" height="100"><text>{c}</text></svg>'
    ),
    "webkit_filter": '<div style="-webkit-filter:opacity(0)">{c}</div>',
    "webkit_filter_variable": '<div style="-webkit-filter:var(--f)">{c}</div>',
    "svg_viewbox_zero": '<svg viewBox="0 0 0 0"><text>{c}</text></svg>',
    "svg_viewbox_no_width": '<svg viewBox="0 0 0 10"><text>{c}</text></svg>',
    "svg_viewbox_negative_height": '<svg viewBox="0,0,10,-1"><text>{c}</text></svg>',
    "svg_fill_none": '<svg><text fill="none">{c}</text></svg>',
    "svg_fill_white": '<svg><text fill="white">{c}</text></svg>',
    "svg_fill_style": '<svg><text style="fill:#fff">{c}</text></svg>',
    "svg_fill_inherited": '<svg fill="#fff"><g><text>{c}</text></g></svg>',
    "svg_fill_opacity": '<svg><text fill-opacity="0">{c}</text></svg>',
    "svg_clip_path_attribute": '<svg><text clip-path="url(#c)">{c}</text></svg>',
    "svg_mask_attribute": '<svg><text mask="url(#m)">{c}</text></svg>',
    "svg_filter": '<svg><text filter="opacity(0)">{c}</text></svg>',
    "svg_translate_far": '<svg><text transform="translate(10000, 0)">{c}</text></svg>',
    "svg_translate_space": '<svg><text transform="translate(500)">{c}</text></svg>',
    "svg_scale_tiny": '<svg><text transform="scale(0.1)">{c}</text></svg>',
    "svg_rotate_far_centre": '<svg><text transform="rotate(5 10000 0)">{c}</text></svg>',
    "svg_rotate_unitless_centre_pair": '<svg><text transform="rotate(5 10)">{c}</text></svg>',
    "svg_text_node": "<svg>{c}</svg>",
    "svg_group_text": "<svg><g>{c}</g></svg>",
    "svg_gradient_text": "<svg><lineargradient>{c}</lineargradient></svg>",
    "svg_tail": "<svg><text></text>{c}</svg>",
    "svg_text_tail_in_group": "<svg><g><text></text>{c}</g></svg>",
    "svg_switch_branch": "<svg><switch><g></g><text>{c}</text></switch></svg>",
    "svg_switch_conditional": (
        '<svg><switch><text systemLanguage="xx">{c}</text><g></g></switch></svg>'
    ),
    "svg_conditional": '<svg><text requiredFeatures="x">{c}</text></svg>',
    "svg_zero_size": '<svg width="0" height="0"><text>{c}</text></svg>',
    "svg_zero_width": '<svg width="0"><text>{c}</text></svg>',
    "svg_zero_style": '<svg style="width:0;height:0"><text>{c}</text></svg>',
    "svg_display_attribute": '<svg><text display="none">{c}</text></svg>',
    "svg_group_display": '<svg><g display="none"><text>{c}</text></g></svg>',
    "svg_opacity_attribute": '<svg><text opacity="0">{c}</text></svg>',
    "svg_visibility_attribute": '<svg><text visibility="hidden">{c}</text></svg>',
    "svg_font_size_attribute": '<svg><text font-size="0">{c}</text></svg>',
    "svg_transform_attribute": '<svg><text transform="scale(0)">{c}</text></svg>',
    "svg_svg_text_after_foreign": ("<svg><foreignObject></foreignObject>{c}</svg>"),
    "popover": "<div popover>{c}</div>",
    "popover_manual": '<div popover="manual">{c}</div>',
    "mathml_annotation": "<math><annotation>{c}</annotation></math>",
    "mathml_annotation_xml": "<math><annotation-xml>{c}</annotation-xml></math>",
    "svg_symbol": "<svg><symbol><text>{c}</text></symbol></svg>",
    "svg_clip_path": "<svg><clipPath><text>{c}</text></clipPath></svg>",
    "svg_mask": "<svg><mask><text>{c}</text></mask></svg>",
    "svg_marker": "<svg><marker><text>{c}</text></marker></svg>",
    "svg_pattern": "<svg><pattern><text>{c}</text></pattern></svg>",
    "details_element": "<details><b>{c}</b></details>",
    "details_text": "<details>{c}</details>",
    "details_text_before_summary": "<details>{c}<summary></summary></details>",
    "details_text_after_summary": "<details><summary></summary>{c}</details>",
    "details_no_summary": "<details><p>{c}</p></details>",
    "details_second_summary": "<details><summary></summary><summary>{c}</summary></details>",
    "details_nested_summary": "<details><div><summary>{c}</summary></div></details>",
    "details_nested_open": "<details><details open>{c}</details></details>",
    "details_overridden_style": (
        '<details><b style="visibility:visible;display:block">{c}</b></details>'
    ),
    "details_tail_of_element": "<details><summary></summary><b></b>{c}</details>",
    "details_open_in_open_closed": (
        "<details open><details><summary></summary>{c}</details></details>"
    ),
    "fill_transparent": '<span style="-webkit-text-fill-color:transparent">{c}</span>',
    "fill_white": '<span style="-webkit-text-fill-color:#fff;background:#fff">{c}</span>',
    "fill_beats_color": (
        '<span style="color:#000;-webkit-text-fill-color:#fff;background:#fff">{c}</span>'
    ),
    "fill_before_color": (
        '<span style="-webkit-text-fill-color:#fff;color:#000;background:#fff">{c}</span>'
    ),
    "fill_unevaluated": '<span style="-webkit-text-fill-color:oklch(1 0 0)">{c}</span>',
    "fill_inherited": (
        '<div style="-webkit-text-fill-color:#fff;background:#fff">'
        '<b style="color:#000">{c}</b></div>'
    ),
    "clip_text": '<span style="background:#fff;-webkit-background-clip:text;color:#000">{c}</span>',
    "clip_text_longhand": '<span style="background-clip:text;color:transparent">{c}</span>',
    "clip_text_shorthand": (
        '<span style="background:linear-gradient(#fff,#fff) text;color:#000">{c}</span>'
    ),
    "background_image_variable": '<span style="color:#000;background-image:var(--g)">{c}</span>',
    "undeclared_on_black": '<div style="background:#000">{c}</div>',
    "undeclared_on_black_attribute": ('<table bgcolor="black"><tr><td>{c}</td></tr></table>'),
    "undeclared_on_black_named": '<div style="background:black">{c}</div>',
    "undeclared_on_unknown_backdrop": '<div style="background:oklch(0 0 0)">{c}</div>',
    "undeclared_on_variable_backdrop": '<div style="background:var(--b)">{c}</div>',
    "undeclared_on_near_opaque_black": '<div style="background:rgba(0,0,0,0.99)">{c}</div>',
    "undeclared_on_inherited_black": '<div style="background:#000"><p><b>{c}</b></p></div>',
    "translucent_white_on_white": (
        '<span style="color:rgba(255,255,255,0.5);background:#fff">{c}</span>'
    ),
    "translucent_on_default_white": '<span style="color:rgba(255,255,255,0.5)">{c}</span>',
    "translucent_background": ('<span style="background:rgba(0,0,0,0.5);color:#7f7f7f">{c}</span>'),
    "translucent_over_image": (
        '<span style="background:url(x.png);color:rgba(255,255,255,0.5)">{c}</span>'
    ),
    "translucent_over_unknown": (
        '<div style="background:oklch(0 0 0)"><b style="color:rgba(0,0,0,0.5)">{c}</b></div>'
    ),
    "translucent_over_translucent": (
        '<div style="background:url(x.png)"><b style="background:rgba(0,0,0,0.5);color:#7f7f7f">'
        "{c}</b></div>"
    ),
    "layered_colour_early": ('<span style="background:#fff,url(x.png) #000;color:#fff">{c}</span>'),
    "two_colour_tokens": '<span style="background:#fff #000;color:#fff">{c}</span>',
    "system_colour_match": '<span style="color:Canvas;background:#fff">{c}</span>',
    "system_colour_window_text": '<span style="color:windowtext;background:#000">{c}</span>',
    "system_colour_unevaluated": '<span style="color:graytext;background:#fff">{c}</span>',
    "legacy_function_mixed": '<span style="color:rgb(255, 255, 100%);background:#fff">{c}</span>',
    "legacy_function_none": '<span style="color:rgb(none, 255, 255);background:#fff">{c}</span>',
    "hwb_comma": '<span style="color:hwb(0, 100%, 0%);background:#fff">{c}</span>',
    "hsl_numbers": '<span style="color:hsl(0 0 100);background:#fff">{c}</span>',
    "colour_overflow": '<span style="color:rgb(1e308% 0 0)">{c}</span>',
    "background_overflow": '<span style="background:rgb(1e308% 0 0);color:#000">{c}</span>',
    "transform_rotate_x": '<div style="transform:rotateX(90deg)">{c}</div>',
    "transform_rotate_y": '<div style="transform:rotateY(90deg)">{c}</div>',
    "transform_rotate3d": '<div style="transform:rotate3d(1,0,0,90deg)">{c}</div>',
    "transform_skew": '<div style="transform:skewX(90deg)">{c}</div>',
    "transform_perspective": (
        '<div style="transform:perspective(1px) translateZ(-1000px)">{c}</div>'
    ),
    "transform_matrix3d_w": (
        '<div style="transform:matrix3d(1,0,0,0,0,1,0,0,0,0,1,0,0,0,0,100)">{c}</div>'
    ),
    "transform_compound_scale": '<div style="transform:scale(.2) scale(.2)">{c}</div>',
    "transform_compound_translate": (
        '<div style="transform:translateX(-600px) translateX(-600px)">{c}</div>'
    ),
    "transform_translate_percent": '<div style="transform:translateX(-100%)">{c}</div>',
    "rotate_axis": '<div style="rotate:y 90deg">{c}</div>',
    "zoom_tiny": '<div style="zoom:0.01">{c}</div>',
    "zoom_percent": '<div style="zoom:1%">{c}</div>',
    "contain_strict": '<div style="contain:strict">{c}</div>',
    "contain_paint_empty": '<div style="contain:paint;height:0">{c}</div>',
    "mask_gradient": ('<div style="mask-image:linear-gradient(transparent,transparent)">{c}</div>'),
    "mask_webkit": '<div style="-webkit-mask:linear-gradient(transparent,transparent)">{c}</div>',
    "margin_viewport_width": '<div style="margin-left:-100vw">{c}</div>',
    "offset_percent_full": '<div style="position:absolute;left:-100%">{c}</div>',
    "offset_viewport_full": '<div style="position:absolute;left:-300vw">{c}</div>',
    "text_indent_viewport": '<p style="text-indent:-100vw">{c}</p>',
    "inset_viewport": '<div style="position:absolute;inset:0 0 0 -100vw">{c}</div>',
    "translate_viewport": '<div style="translate:-100vw">{c}</div>',
    "offset_mid_range": '<div style="position:absolute;left:-500px">{c}</div>',
    "url_backdrop_white_text": '<span style="background:url(x.png);color:#fff">{c}</span>',
    "url_fallback_matches_text": '<span style="background:#fff url(x.png);color:#fff">{c}</span>',
    "url_backdrop_translucent_text": (
        '<div style="background:url(x.png)"><b style="color:rgba(255,255,255,0.5)">{c}</b></div>'
    ),
    "gradient_stop_matches_text": (
        '<span style="background:linear-gradient(#fff,#000);color:#fff">{c}</span>'
    ),
    "gradient_stop_matches_default_text": (
        '<span style="background:linear-gradient(#fff,#000)">{c}</span>'
    ),
    "gradient_fallback_matches_text": (
        '<span style="background:linear-gradient(#000,#111) #fff;color:#fff">{c}</span>'
    ),
    "gradient_with_blue": (
        '<span style="background:linear-gradient(#fff,blue);color:#fff">{c}</span>'
    ),
    "gradient_transparent_stop_white_text": (
        '<span style="background:linear-gradient(#fff,transparent);color:#fff">{c}</span>'
    ),
    "gradient_translucent_stop": (
        '<span style="background:linear-gradient(#fff,rgba(0,0,0,.5));color:#7f7f7f">{c}</span>'
    ),
    "gradient_with_url": (
        '<span style="background:linear-gradient(#fff,#fff),url(x.png);color:#fff">{c}</span>'
    ),
    "gradient_text_matches_blended_stop": (
        '<span style="background:linear-gradient(#000,#fff);color:rgba(0,0,0,0.5)">{c}</span>'
    ),
    "translucent_background_over_gradient": (
        '<div style="background:linear-gradient(#000,#fff)">'
        '<b style="background:rgba(0,0,0,0.5);color:#7f7f7f">{c}</b></div>'
    ),
    "translucent_background_over_url_fallback": (
        '<div style="background:rgba(0,0,0,0.5) url(x.png)"><b style="color:#7f7f7f">{c}</b></div>'
    ),
    "image_adds_white": (
        '<span style="background:url(x.png), linear-gradient(#000,#111);color:#fff">{c}</span>'
    ),
    "image_over_images_over_gradient": (
        '<span style="background:url(a.png), url(b.png), linear-gradient(#000,#111);'
        'color:#fff">{c}</span>'
    ),
    "gradient_clear_over_url": (
        '<span style="background:linear-gradient(transparent,#000),url(x.png);'
        'color:#fff">{c}</span>'
    ),
    "gradient_clear_over_black_parent": (
        '<div style="background:#000"><span style="background:linear-gradient(transparent,#fff);'
        'color:#000">{c}</span></div>'
    ),
    "gradient_translucent_over_black_parent": (
        '<div style="background:#000"><span style="background:linear-gradient('
        "rgba(255,255,255,0.5),"
        'rgba(255,255,255,0.5));color:#808080">{c}</span></div>'
    ),
    "gradient_clear_over_unknown_parent": (
        '<div style="background:oklch(0 0 0)"><span style="background:linear-gradient(transparent,'
        '#fff);color:#888">{c}</span></div>'
    ),
    "gradient_overlay_over_url": (
        '<span style="background:linear-gradient(rgba(0,0,0,.5),rgba(0,0,0,.5)),url(x.png);'
        'color:#7f7f7f">{c}</span>'
    ),
    "transparent_replaces_a_stale_colour_rule": (
        "<style>span{{background-color:#fff}}</style>"
        '<div style="background:#000"><span style="background-color:transparent">{c}</span></div>'
    ),
    "transparent_replaces_an_earlier_colour": (
        '<div style="background:#000"><span style="background-color:#fff;'
        'background-color:transparent">{c}</span></div>'
    ),
    "initial_replaces_an_earlier_colour": (
        '<div style="background:#000"><span style="background-color:#fff;'
        'background-color:initial">{c}</span></div>'
    ),
    "shorthand_resets_the_colour": (
        '<div style="background:#000"><span style="background-color:#fff;'
        'background:none">{c}</span></div>'
    ),
    "old_webkit_gradient": (
        '<span style="color:#000;'
        'background-image:-webkit-gradient(linear,0 0,0 100%,from(#000),to(#000))">{c}</span>'
    ),
    "old_webkit_gradient_shorthand": (
        '<span style="color:#000;background:-webkit-gradient(linear,0 0,0 100%,from(#000))">'
        "{c}</span>"
    ),
    "image_set_backdrop": '<span style="color:#000;background:image-set(url(a.png) 1x)">{c}</span>',
    "element_backdrop": '<span style="color:#000;background-image:element(#x)">{c}</span>',
    "link_on_link_blue": (
        '<div style="background:#0000ee"><a href="https://example.com/">{c}</a></div>'
    ),
    "link_on_visited_purple": (
        '<div style="background:#551a8b"><a href="https://example.com/">{c}</a></div>'
    ),
    "link_with_no_colour_on_black": (
        '<div style="background:#000"><a href="https://example.com/">{c}</a></div>'
    ),
    "image_longhand": '<span style="background-image:url(x.png);color:#fff">{c}</span>',
    "td_background_white_text": (
        '<td background="https://example.com/b.png" style="color:#fff">{c}</td>'
    ),
    "margin_side_forward": '<div style="margin-left:601px">{c}</div>',
    "margin_side_viewport": '<div style="margin-left:100vw">{c}</div>',
    "indent_viewport": '<p style="text-indent:100vw">{c}</p>',
    "margin_single_value": '<div style="margin:601px">{c}</div>',
    "margin_horizontal_component": '<div style="margin:0 0 0 601px">{c}</div>',
    "inset_percent": '<div style="position:absolute;right:100%">{c}</div>',
    "inset_viewport_width": '<div style="position:absolute;left:100vw">{c}</div>',
    "inset_viewport_height": '<div style="position:absolute;bottom:100vh">{c}</div>',
    "inset_logical_percent": '<div style="position:absolute;inset-inline-end:100%">{c}</div>',
    "translate_function_viewport": '<div style="transform:translateX(-50vw)">{c}</div>',
    "margin_over_cap": '<div style="margin-top:2001px">{c}</div>',
    "margin_em_over_cap": '<div style="margin-left:101em">{c}</div>',
    "margin_percent_over_cap": '<div style="margin-left:101%">{c}</div>',
    "positioned_forward": '<div style="position:absolute;right:150px">{c}</div>',
    "positioned_bottom": '<div style="position:absolute;bottom:1000px">{c}</div>',
    "inset_forward": '<div style="position:absolute;inset:0 0 0 1000px">{c}</div>',
    "indent_forward": '<p style="text-indent:300px">{c}</p>',
    "translate_forward": '<div style="translate:1000px">{c}</div>',
    "box_calc_half": '<div style="width:calc(50% - 10px);overflow:hidden">{c}</div>',
    "box_calc_small_share": '<div style="width:calc(49% - 10px);overflow:hidden">{c}</div>',
    "box_calc_wide_gutter": '<div style="width:calc(100% - 101px);overflow:hidden">{c}</div>',
    "box_calc_negative_gutter": '<div style="width:calc(100% - -5px);overflow:hidden">{c}</div>',
    "box_calc_sum": '<div style="width:calc(100% + 5px);overflow:hidden">{c}</div>',
    "box_function_clipped": '<div style="height:min(0px, 1px);overflow:hidden">{c}</div>',
    "size_unevaluated_relative": '<span style="font-size:calc(0.01em + 0px)">{c}</span>',
    "size_unevaluated_em": '<span style="font-size:calc(1em + 2px)">{c}</span>',
    "size_unevaluated_bound": '<span style="font-size:calc(min(0px, 1%) * -1)">{c}</span>',
    "size_unevaluated_percent": '<span style="font-size:calc(100% - 1px)">{c}</span>',
    "size_unevaluated_garbage": '<span style="font-size:calc(1em+2px)">{c}</span>',
    "size_unevaluated_shorthand": '<span style="font:calc(0.01em + 0px) a">{c}</span>',
    "offscreen": '<span style="position:absolute;left:-9999px">{c}</span>',
    "text_indent": '<p style="text-indent:-5000px">{c}</p>',
    "clipped_box": '<div style="max-height:0;overflow:hidden">{c}</div>',
    "mso_hide": '<div style="mso-hide:all">{c}</div>',
    "hidden_attr": "<span hidden>{c}</span>",
    "hidden_attr_value": '<div hidden="until-found">{c}</div>',
    "class_rule": "<style>.h{{display:none}}</style><span class='x h'>{c}</span>",
    "id_rule": "<style>#h{{visibility:hidden}}</style><span id='h'>{c}</span>",
    "tag_rule": "<style>em{{font-size:0}}</style><em>{c}</em>",
    "tag_class_rule": "<style>b.h,i{{opacity:0}}</style><b class='h'>{c}</b>",
    "script": "<script>var x = '{c}';</script>",
    "style_text": "<style>/* {c} */</style>",
    "head_title": "<head><title>{c}</title></head>",
    "comment": "<!-- {c} -->",
    "conditional_comment": "<!--[if mso]>{c}<![endif]-->",
    "template": "<template>{c}</template>",
    "iframe": "<iframe>{c}</iframe>",
    "nested_in_hidden": '<div style="display:none"><p><b>{c}</b></p></div>',
    "important_spaced": '<span style="display:none ! important">{c}</span>',
    "important_comment": '<span style="display:none !/**/important">{c}</span>',
    "important_escaped": '<span style="display:none !\\69mportant">{c}</span>',
    "class_case_sheet": "<style>.Hide{{display:none}}</style><span class='hIDE'>{c}</span>",
    "id_case_sheet": "<style>#Box{{display:none}}</style><span id='bOX'>{c}</span>",
    "class_escaped_selector": "<style>.\\68 ide{{display:none}}</style><b class='hide'>{c}</b>",
    "cdo_cdc": "<style><!-- .h{{display:none}} --></style><span class='h'>{c}</span>",
    "charset_rule": '<style>@charset "utf-8"; .h{{display:none}}</style><b class="h">{c}</b>',
    "import_rule": "<style>@import url(a.css);.h{{display:none}}</style><b class='h'>{c}</b>",
    "after_at_block": (
        "<style>@media print{{.x{{color:red}}}} .h{{display:none}}</style><b class='h'>{c}</b>"
    ),
    "after_failed_rule": "<style>a;b;.h{{display:none}}</style><b class='h'>{c}</b>",
    "string_with_comment_start": "<span style=\"content:'/*';display:none\">{c}</span>",
    "escaped_comment_start": '<span style="x:\\/* ;display:none;y:z */">{c}</span>',
    "unclosed_comment_style": '<span style="/* display:none">{c}</span>',
    "font_zero_shorthand": '<span style="font:0/0 a">{c}</span>',
    "font_small_shorthand": '<span style="font:italic bold 0px serif">{c}</span>',
    "dialog": "<dialog>{c}</dialog>",
    "datalist": "<datalist><option>{c}</option></datalist>",
    "svg_desc": "<svg><desc>{c}</desc></svg>",
    "svg_defs": "<svg><defs><text>{c}</text></defs></svg>",
    "svg_metadata": "<svg><metadata>{c}</metadata></svg>",
    "padded_display_inline": '<span style="display:' + " " * 5000 + 'none">{c}</span>',
    "padded_font_size": '<span style="font-size:0.' + "0" * 5000 + 'px">{c}</span>',
    "padded_opacity": '<span style="opacity:0.' + "0" * 5000 + '">{c}</span>',
    "padded_display_sheet": "<style>.h{{display:"
    + " " * 20000
    + "none}}</style><b class=h>{c}</b>",
    "soft_child_text_stays_hidden": '<div style="font-size:0">{c}<b>{c}</b></div>',
    "hidden_after_filler_rules": (
        "<style>" + ".f{{color:red}}" * 6000 + ".h{{display:none}}</style><b class=h>{c}</b>"
    ),
    "url_quote_sheet": (
        '<style>.x{{background:url(a"b)}}.h{{display:none}}.y{{background:url(c"d)}}</style>'
        "<b class=h>{c}</b>"
    ),
    "url_quote_same_rule": (
        '<style>.h{{background:url(a"b);display:none;background:url(c"d)}}</style>'
        "<b class=h>{c}</b>"
    ),
    "url_quote_single_sheet": (
        "<style>.h{{background:url(a'b);display:none;background:url(c'd)}}</style>"
        "<b class=h>{c}</b>"
    ),
    "url_escaped_name_sheet": (
        '<style>.h{{background:\\75rl(a"b);display:none;x:\\75 rl(c"d)}}</style><b class=h>{c}</b>'
    ),
    "url_comment_in_body": (
        "<style>.h{{background:url(a/*);display:none;b:c*/d)}}</style><b class=h>{c}</b>"
    ),
    "url_quote_inline": (
        "<span style='background:url(a\"b);display:none;background:url(c\"d)'>{c}</span>"
    ),
    "url_quote_inline_no_hide": "<span style='background:url(a\"b)'>{c}</span>",
    "important_sheet_beats_inline_size": (
        "<style>.h{{font-size:0 !important}}</style><b class=h style='font-size:13px'>{c}</b>"
    ),
    "important_sheet_beats_inline_visibility": (
        "<style>.h{{visibility:hidden !important}}</style>"
        "<b class=h style='visibility:visible'>{c}</b>"
    ),
    "important_sheet_beats_inline_color": (
        "<style>.h{{color:#fff !important}}</style><b class=h style='color:#000'>{c}</b>"
    ),
    "important_sheet_display_vs_inline": (
        "<style>.h{{display:none !important}}</style><b class=h style='display:block'>{c}</b>"
    ),
    "important_inline_display_vs_sheet": (
        "<style>.h{{display:block !important}}</style><b class=h style='display:none'>{c}</b>"
    ),
    "important_earlier_in_list": '<span style="font-size:0 !important;font-size:13px">{c}</span>',
    "important_inherited_by_child": (
        "<style>.h{{font-size:0 !important}}</style>"
        "<div class=h><b style='font-size:0'>{c}</b></div>"
    ),
    "fallback_color_with_image": (
        '<span style="background:#fff url(x.png) no-repeat;color:#fff">{c}</span>'
    ),
    "fallback_color_with_gradient": (
        '<span style="background:linear-gradient(#000,#111) #fff;color:#fff">{c}</span>'
    ),
    "fallback_background_color_and_image": (
        '<span style="background-image:url(x.png);background-color:#fff;color:#fff">{c}</span>'
    ),
    "fallback_on_parent": (
        '<div style="background:#fff url(x.png)"><span style="color:#fff">{c}</span></div>'
    ),
    "fallback_from_sheet": (
        "<style>.h{{background:url(x.png)}}</style>"
        "<span class=h style='background-color:#fff;color:#fff'>{c}</span>"
    ),
    "color_on_parent_bg": (
        '<div style="background:#123456"><span style="color:#123456">{c}</span></div>'
    ),
    "size_exponent_zero": '<span style="font-size:0e0px">{c}</span>',
    "size_exponent_tiny": '<span style="font-size:1e-9px">{c}</span>',
    "size_exponent_unitless_zero": '<span style="font-size:0e0">{c}</span>',
    "opacity_exponent_zero": '<span style="opacity:0e0">{c}</span>',
    "opacity_exponent_tiny": '<span style="opacity:1e-9">{c}</span>',
    "opacity_calc": '<span style="opacity:calc(0)">{c}</span>',
    "opacity_min": '<span style="opacity:min(0,1)">{c}</span>',
    "opacity_percent_zero": '<span style="opacity:0%">{c}</span>',
    "offset_exponent": '<span style="position:absolute;left:-1e9px">{c}</span>',
    "offset_calc": '<span style="position:absolute;left:calc(0px - 9999px)">{c}</span>',
    "indent_min": '<p style="text-indent:min(-5000px,1px)">{c}</p>',
    "size_calc_divide_zero": '<span style="font-size:calc(0px / 0)">{c}</span>',
    "opacity_calc_divide_zero": '<span style="opacity:calc(0/0)">{c}</span>',
    "opacity_calc_nan": '<span style="opacity:calc(nan)">{c}</span>',
    "opacity_calc_percent": '<span style="opacity:calc(0%)">{c}</span>',
    "opacity_calc_small_percent": '<span style="opacity:calc(0.2%)">{c}</span>',
    "size_min_nan_second": '<span style="font-size:min(20px, nan * 1px)">{c}</span>',
    "opacity_min_percent": '<span style="opacity:min(0%,1)">{c}</span>',
    "size_calc_nan": '<span style="font-size:calc(0px * nan)">{c}</span>',
    "size_calc_infinity": '<span style="font-size:calc(-infinity * 1px)">{c}</span>',
    "offset_calc_infinity": (
        '<span style="position:absolute;left:calc(-infinity * 1px)">{c}</span>'
    ),
    "size_webkit_calc": '<span style="font-size:-webkit-calc(0px)">{c}</span>',
    "size_moz_calc": '<span style="font-size:-moz-calc(0px)">{c}</span>',
    "size_round": '<span style="font-size:round(0.4px,1px)">{c}</span>',
    "size_abs": '<span style="font-size:abs(0px)">{c}</span>',
    "opacity_sin": '<span style="opacity:sin(0)">{c}</span>',
    "opacity_round": '<span style="opacity:round(0.2)">{c}</span>',
    "opacity_abs": '<span style="opacity:abs(0)">{c}</span>',
    "font_shorthand_calc_zero": '<span style="font:calc(0px) a">{c}</span>',
    "font_shorthand_unknown_function": '<span style="font:round(1px) a">{c}</span>',
    "visibility_unknown_function": '<span style="visibility:round(1px)">{c}</span>',
    "var_undefined_fallback": '<span style="font-size:var(--undefined, 0px)">{c}</span>',
    "var_margin_shorthand": '<span style="margin:var(--m)">{c}</span>',
    "var_from_a_sibling": (
        '<div style="font-size:0"><span style="font-size:var(--x)">{c}</span></div>'
        '<i style="--x:16px"></i>'
    ),
    "var_colour_from_a_sibling": (
        '<div style="color:#fff;background:#fff"><span style="color:var(--c)">{c}</span></div>'
        '<i style="--c:red"></i>'
    ),
    "var_visibility_from_a_sibling": (
        '<div style="visibility:hidden"><span style="visibility:var(--v)">{c}</span></div>'
        '<i style="--v:visible"></i>'
    ),
    "var_from_a_class_on_a_sibling": (
        "<style>.z{{--x:16px}}</style>"
        '<div style="font-size:0"><span style="font-size:var(--x)">{c}</span></div><b class=z></b>'
    ),
    "var_from_a_descendant": (
        '<div style="font-size:0"><span style="font-size:var(--x)">{c}</span>'
        '<b style="--x:16px"></b></div>'
    ),
    "var_name_case": (
        '<div style="font-size:0"><span style="--X:16px;font-size:var(--x)">{c}</span></div>'
    ),
    "var_declared_in_a_media_rule": (
        "<style>@media (min-width:1px){{.b{{--x:0px}}}}.a{{--x:16px}}</style>"
        "<span class=a style='font-size:var(--x)'>{c}</span>"
    ),
    "var_declared_in_a_nested_rule": (
        "<style>.n{{.m{{--x:0px}}}}</style><span style='--x:16px;font-size:var(--x)'>{c}</span>"
    ),
    "var_registered_property": (
        "<style>@property --x{{syntax:'*';inherits:false;initial-value:0px}}</style>"
        "<span style='--x:16px;font-size:var(--x)'>{c}</span>"
    ),
    "var_declared_by_an_unread_selector": (
        "<style>.p .a{{--x:0px}}</style>"
        "<span class=a style='--x:16px;font-size:var(--x)'>{c}</span>"
    ),
    "var_css_wide_keyword": '<span style="--x:initial;font-size:var(--x, 13px)">{c}</span>',
    "var_inherit_keyword": '<span style="--x:inherit;font-size:var(--x, 13px)">{c}</span>',
    "var_unset_keyword": '<span style="--x:unset;font-size:var(--x, 13px)">{c}</span>',
    "var_declared_zero": '<span style="--z:0px;font-size:var(--z)">{c}</span>',
    "var_unresolved_size": '<span style="font-size:var(--x)">{c}</span>',
    "var_unresolved_opacity": '<span style="opacity:var(--o)">{c}</span>',
    "var_unresolved_visibility": '<span style="visibility:var(--v)">{c}</span>',
    "var_unresolved_offset": '<span style="position:absolute;left:var(--x)">{c}</span>',
    "var_unresolved_display": '<span style="display:var(--d)">{c}</span>',
    "env_opacity": '<span style="opacity:env(x)">{c}</span>',
    "env_size_with_fallback": '<span style="font-size:env(x, 13px)">{c}</span>',
    "var_cycle": '<span style="--a:var(--b);--b:var(--a);font-size:var(--a)">{c}</span>',
    "var_zero_opacity": '<span style="--o:0;opacity:var(--o)">{c}</span>',
    "var_offscreen": '<span style="--l:-9999px;position:absolute;left:var(--l)">{c}</span>',
    "var_hidden_visibility": '<span style="--v:hidden;visibility:var(--v)">{c}</span>',
    "var_clipped_empty_box": ('<div style="overflow:hidden;--h:0;height:var(--h)">{c}</div>'),
    "var_sheet_declares_inline_reads": (
        "<style>.a{{--z:0px}}</style><span class=a style='font-size:var(--z)'>{c}</span>"
    ),
    "var_sheet_reads_inline_declares": (
        "<style>.a{{font-size:var(--z)}}</style><span class=a style='--z:0px'>{c}</span>"
    ),
    "var_sheet_declares_sheet_reads": (
        "<style>.a{{--z:0px}}.b{{font-size:var(--z)}}</style><span class='a b'>{c}</span>"
    ),
    "var_two_style_elements": (
        "<style>.a{{--z:0px}}</style><style>.a{{font-size:var(--z)}}</style>"
        "<span class=a>{c}</span>"
    ),
    "clip_and_zero_box_from_two_rules": (
        "<style>.a{{overflow:hidden}}.b{{height:0}}</style><div class='a b'>{c}</div>"
    ),
    "var_important_beats_inline": (
        "<style>.a{{--z:0px !important}}</style>"
        "<span class=a style='--z:13px;font-size:var(--z)'>{c}</span>"
    ),
    "var_inline_overrides_sheet_into_zero": (
        "<style>.a{{--z:13px;font-size:var(--z)}}</style><span class=a style='--z:0px'>{c}</span>"
    ),
    "var_order_is_unknown_hiding_wins": (
        '<span style="--z:13px;font-size:var(--z);font-size:0">{c}</span>'
    ),
    "size_calc_zero": '<span style="font-size:calc(0px)">{c}</span>',
    "size_min": '<span style="font-size:min(0px,12px)">{c}</span>',
    "size_min_unknown": '<span style="font-size:min(0px,var(--x))">{c}</span>',
    "size_clamp": '<span style="font-size:clamp(0px,0px,0px)">{c}</span>',
    "size_max_zero": '<span style="font-size:max(0px,0px)">{c}</span>',
    "size_calc_product": '<span style="font-size:calc(12px * 0)">{c}</span>',
    "size_calc_difference": '<span style="font-size:calc((2px + 3px) - 5px)">{c}</span>',
    "size_calc_exponent": '<span style="font-size:calc(1e-9px)">{c}</span>',
    "size_calc_too_deep": '<span style="font-size:'
    + "calc(" * 60
    + "12px"
    + ")" * 60
    + '">{c}</span>',
    "clipped_box_calc": '<div style="max-height:calc(0px);overflow:hidden">{c}</div>',
    "cascade_attr_order_hv": (
        "<style>.v{{font-size:14px}}.h{{font-size:0}}</style><span class='h v'>{c}</span>"
    ),
    "cascade_attr_order_vh": (
        "<style>.v{{font-size:14px}}.h{{font-size:0}}</style><span class='v h'>{c}</span>"
    ),
    "cascade_visibility_hv": (
        "<style>.v{{visibility:visible}}.h{{visibility:hidden}}</style><span class='h v'>{c}</span>"
    ),
    "cascade_visibility_vh": (
        "<style>.v{{visibility:visible}}.h{{visibility:hidden}}</style><span class='v h'>{c}</span>"
    ),
    "cascade_tag_class_hv": (
        "<style>span.v{{font-size:14px}}span.h{{font-size:0}}</style><span class='h v'>{c}</span>"
    ),
    "cascade_tag_class_vh": (
        "<style>span.v{{font-size:14px}}span.h{{font-size:0}}</style><span class='v h'>{c}</span>"
    ),
    "cascade_important_hv": (
        "<style>.v{{font-size:14px !important}}.h{{font-size:0 !important}}</style>"
        "<span class='h v'>{c}</span>"
    ),
    "cascade_important_vh": (
        "<style>.v{{font-size:14px !important}}.h{{font-size:0 !important}}</style>"
        "<span class='v h'>{c}</span>"
    ),
    "cascade_across_style_elements": (
        "<style>.v{{font-size:14px}}</style><style>.h{{font-size:0}}</style>"
        "<span class='h v'>{c}</span>"
    ),
    "cascade_class_beats_tag": (
        "<style>.h{{font-size:0}}span{{font-size:14px}}</style><span class=h>{c}</span>"
    ),
    "cascade_id_beats_class": (
        "<style>#i{{font-size:0}}.v{{font-size:14px}}</style><span id=i class=v>{c}</span>"
    ),
    "cascade_parent_class_child_two_classes": (
        "<style>.v{{font-size:14px}}.h{{font-size:0}}</style>"
        "<div class='h'><b class='h v'>{c}</b></div>"
    ),
    "cascade_important_sheet_beats_later_normal": (
        "<style>.h{{font-size:0 !important}}.v{{font-size:14px}}</style>"
        "<span class='v h'>{c}</span>"
    ),
    "cascade_later_rule_same_class": (
        "<style>.h{{font-size:14px}}.v{{font-size:14px}}.h{{font-size:0}}</style>"
        "<span class='v h'>{c}</span>"
    ),
    "selector_tag_id_then_id": (
        "<style>span#x{{font-size:0}}#x{{font-size:14px}}</style><span id=x>{c}</span>"
    ),
    "selector_id_then_tag_id": (
        "<style>#x{{font-size:14px}}span#x{{font-size:0}}</style><span id=x>{c}</span>"
    ),
    "selector_tag_id_visibility_then_id": (
        "<style>span#x{{visibility:hidden}}#x{{visibility:visible}}</style><span id=x>{c}</span>"
    ),
    "selector_id_then_tag_id_visibility": (
        "<style>#x{{visibility:visible}}span#x{{visibility:hidden}}</style><span id=x>{c}</span>"
    ),
    "selector_tag_id_beats_class": (
        "<style>span#x{{font-size:0}}.v{{font-size:14px}}</style><span id=x class=v>{c}</span>"
    ),
    "transparent_bg_no_coloured_ancestor": (
        '<span style="background:transparent;color:#fff">{c}</span>'
    ),
    "uniform_gradient": '<span style="background:linear-gradient(#fff,#fff);color:#fff">{c}</span>',
    "uniform_gradient_stops_and_positions": (
        '<span style="background:linear-gradient(to right,white 0%,#ffffff 50%,rgb(255,255,255));'
        'color:#fff">{c}</span>'
    ),
    "uniform_gradient_image": (
        '<span style="background-image:radial-gradient(circle at 50% 50%,#fff,#fff);'
        'color:#fff">{c}</span>'
    ),
    "uniform_gradient_on_parent": (
        '<div style="background-image:linear-gradient(white,white)">'
        '<span style="color:white">{c}</span></div>'
    ),
    "empty_background_attribute": '<td background="" style="color:#fff">{c}</td>',
    "blank_background_attribute": '<td background="  " style="color:#fff">{c}</td>',
    "blank_background_attribute_with_bgcolor": (
        "<table><tr><td background=' ' bgcolor=#fff><font color=#fff>{c}</font></td></tr></table>"
    ),
    "fallback_with_background_attribute": (
        '<table><tr><td bgcolor="#fff" background="https://example.com/b.png">'
        '<font color="#fff">{c}</font></td></tr></table>'
    ),
}

NONFINITE_MATH = (
    "clamp(16px,calc(nan*1vw),24px)",
    "clamp(16px,calc(1vw*nan),24px)",
    "clamp(16px,1vw*NaN,24px)",
    "clamp(16px,calc(0/0*1vw),24px)",
    "clamp(16px,calc(nan*1px + 1vw),24px)",
    "clamp(16px,calc(infinity*1vw - infinity*1vw),24px)",
    "clamp(16px,calc(1vw/0 - 1vw/0),24px)",
    "min(24px,calc(nan*1vw))",
    "calc(nan*1ex)",
    "clamp(16px,calc((1vw + 1e308px)*2*0 + 20px),24px)",
    "clamp(16px,calc((1vw + 1e308px + 1e308px)*0 + 20px),24px)",
    "clamp(16px,calc((1e308px + 1vw)*10*0 + 20px),24px)",
    "clamp(16px,calc(((1vw + 1e300px)*1e9)*0 + 20px),24px)",
    "clamp(16px,calc((1vw + 1e308px + 1e308px)*0),24px)",
    "clamp(16px,calc(1vw + 1e308px + 1e308px - (1vw + 1e308px + 1e308px)),24px)",
    "clamp(16px,calc((1vw - 1e308px - 1e308px)*0 + 20px),24px)",
    "clamp(16px,calc(max(1vw, 1e308px)*10*0),24px)",
    "clamp(16px,calc(1vw*1e40*0),24px)",
    "clamp(16px,calc(1e99vw*0),24px)",
    "clamp(16px,calc(1vw*1e20*1e20*0),24px)",
    "clamp(16px,1vw*1e300*1e300*0,24px)",
    "clamp(16px,calc(1vw*1e300*1e300*0 + 20px),24px)",
    "clamp(16px,calc(1vw*1e300*1e300 - 1vw*1e300*1e300),24px)",
    "clamp(16px,calc(1vw/1e-300/1e-300*0),24px)",
    "clamp(16px,calc(1e999vw*0 + 20px),24px)",
    "clamp(16px,calc(min(1vw,-infinity*1px)*0),24px)",
    "clamp(16px,calc(min(1vw,-infinity*1px) + infinity*1px),24px)",
    "clamp(16px,calc(min(1vw,-infinity*1px)*0 + 20px),24px)",
    "clamp(16px,calc(0*min(1vw,-infinity*1px) + 20px),24px)",
    "clamp(-infinity*1px,1vw,-infinity*1px)",
    "calc(min(1vw,-infinity*1px)*0 + 20px)",
    "max(14px,calc(0*min(1vw,-infinity*1px) + 20px))",
    "min(24px,calc(max(1vw,infinity*1px)*0))",
    "clamp(16px,calc(max(1vw,infinity*1px)*0 + 20px),24px)",
    "clamp(16px,calc(max(1vw,infinity*1px) - max(1vw,infinity*1px)),24px)",
)
REJECTED_MATH = (
    "clamp(16px,2vw + 1foo,20px)",
    "clamp(16px,2deg,20px)",
    "clamp(16px,foo,20px)",
    "clamp(16px,1vw*1px,24px)",
    "clamp(16px,calc(1vw*1px),24px)",
    "clamp(16px,1px/1vw,24px)",
    "clamp(16px,1vw/1px,24px)",
    "clamp(16px,2vw + 1,24px)",
    "clamp(16px,2vw,24)",
    "clamp(16px,2vw*foo,20px)",
    "clamp(16px,foo*2vw,20px)",
    "clamp(16px,2vw/foo,20px)",
)
HIDDEN_VECTORS |= (
    {
        f"math_nonfinite_{i}": f'<p style="font-size:{css}">{{c}}</p>'
        for i, css in enumerate(NONFINITE_MATH)
    }
    | {
        f"math_nonfinite_chain_{i}": (
            '<div style="font-size:.3em"><div style="font-size:.3em">'
            f'<div style="font-size:.3em"><p style="font-size:{css}">{{c}}</p></div></div></div>'
        )
        for i, css in enumerate(NONFINITE_MATH)
    }
    | {
        f"math_rejected_{i}": (
            f'<p style="font-size:2px;font-size:{css};transform:scale(.6)">{{c}}</p>'
        )
        for i, css in enumerate(REJECTED_MATH)
    }
)

# A relative, inherited or unrecognised child value must never clear a hiding parent (T-04).
INHERITED_HIDDEN_VECTORS = {
    "size_em": '<span style="font-size:0"><span style="font-size:1em">{c}</span></span>',
    "size_percent": '<span style="font-size:0"><span style="font-size:100%">{c}</span></span>',
    "size_10em": '<span style="font-size:0"><span style="font-size:10em">{c}</span></span>',
    "size_shorthand_em": '<span style="font-size:0"><span style="font:1em a">{c}</span></span>',
    "size_shorthand_2em": '<span style="font-size:0px"><b style="font:2em Arial">{c}</b></span>',
    "size_rem": '<span style="font-size:0"><span style="font-size:1rem">{c}</span></span>',
    "size_ex": '<span style="font-size:0"><span style="font-size:1ex">{c}</span></span>',
    "size_ch": '<span style="font-size:0"><span style="font-size:1ch">{c}</span></span>',
    "size_vw": '<span style="font-size:0"><span style="font-size:5vw">{c}</span></span>',
    "size_larger": '<span style="font-size:0"><span style="font-size:larger">{c}</span></span>',
    "size_inherit": '<span style="font-size:0"><span style="font-size:inherit">{c}</span></span>',
    "size_unset": '<span style="font-size:0"><span style="font-size:unset">{c}</span></span>',
    "size_calc": '<span style="font-size:0"><b style="font-size:calc(1px+1em)">{c}</b></span>',
    "size_var": '<span style="font-size:0"><span style="font-size:var(--s)">{c}</span></span>',
    "size_unitless": '<span style="font-size:0"><span style="font-size:12">{c}</span></span>',
    "size_garbage": '<span style="font-size:0"><span style="font-size:bogus">{c}</span></span>',
    "size_trailing_dot": '<span style="font-size:0"><b style="font-size:12.px">{c}</b></span>',
    "font_shorthand_13px": '<span style="font-size:0"><b style="font:13px Arial">{c}</b></span>',
    "font_shorthand_full": (
        '<span style="font-size:0"><b style="font:italic bold 14px/1.5 a">{c}</b></span>'
    ),
    "font_shorthand_keyword": '<span style="font-size:0"><b style="font:large a">{c}</b></span>',
    "font_shorthand_initial": '<span style="font-size:0"><b style="font:initial">{c}</b></span>',
    "font_shorthand_spaced_line_height": (
        '<span style="font-size:0"><b style="font:12px / 1.5 Arial">{c}</b></span>'
    ),
    "font_no_family": '<span style="font-size:0"><b style="font:12px">{c}</b></span>',
    "font_keyword_no_family": '<span style="font-size:0"><b style="font:large">{c}</b></span>',
    "font_unknown_prefix": '<span style="font-size:0"><b style="font:bogus 12px a">{c}</b></span>',
    "font_initial_with_family": (
        '<span style="font-size:0"><b style="font:initial a">{c}</b></span>'
    ),
    "font_no_family_line_height": (
        '<span style="font-size:0"><b style="font:12px/1.5">{c}</b></span>'
    ),
    "font_tiny_size_in_invalid_shorthand": '<b style="font:bogus 0 a">{c}</b>',
    "size_calc_under_tiny": (
        '<span style="font-size:0"><b style="font-size:calc(12px)">{c}</b></span>'
    ),
    "size_max_under_tiny": (
        '<span style="font-size:0"><b style="font-size:max(12px,1px)">{c}</b></span>'
    ),
    "size_calc_var_top_level_then_zero": '<b style="font-size:12px;font-size:calc(0px)">{c}</b>',
    "size_sheet_em": ('<style>b{{font-size:1em}}</style><div style="font-size:0"><b>{c}</b></div>'),
    "size_sheet_absolute_then_inline_em": (
        "<style>.a{{font-size:12px}}</style>"
        '<div style="font-size:0"><b class=a style="font-size:1em">{c}</b></div>'
    ),
    "size_same_element_absolute_then_em": (
        '<div style="font-size:0"><b style="font-size:12px;font-size:1em">{c}</b></div>'
    ),
    "size_same_element_zero_then_garbage": '<b style="font-size:0;font-size:bogus">{c}</b>',
    "size_important_garbage": ('<b style="font-size:0;font-size:bogus !important">{c}</b>'),
    "visibility_inherit": (
        '<div style="visibility:hidden"><b style="visibility:inherit">{c}</b></div>'
    ),
    "visibility_unset": '<div style="visibility:hidden"><b style="visibility:unset">{c}</b></div>',
    "visibility_revert": (
        '<div style="visibility:hidden"><b style="visibility:revert">{c}</b></div>'
    ),
    "visibility_invalid": (
        '<div style="visibility:hidden"><b style="visibility:bogus">{c}</b></div>'
    ),
    "visibility_sheet_visible_then_inline_inherit": (
        "<style>.v{{visibility:visible}}</style>"
        '<div style="visibility:hidden"><b class=v style="visibility:inherit">{c}</b></div>'
    ),
    "visibility_hidden_then_garbage": '<b style="visibility:hidden;visibility:bogus">{c}</b>',
}


@pytest.mark.parametrize("name", sorted({**HIDDEN_VECTORS, **INHERITED_HIDDEN_VECTORS}))
def test_hidden_vector_is_removed(name: str) -> None:
    # In a <div>: a vector ending in <b> and followed by <p> is the hoisting case, tested apart.
    html = f"<html><body><p>before</p><div>{_vector(name)}</div><p>after</p></body></html>"
    result = html_to_text(html)
    assert CANARY not in result.text
    assert result.text == "before\n\nafter"
    assert set(result.notes) & {NOTE_HIDDEN, NOTE_STRUCTURE, NOTE_COMMENTS}


@pytest.mark.parametrize(
    "visible",
    [
        '<span style="color:#fff;background:#000">{c}</span>',
        '<table bgcolor="#222222"><tr><td style="color:#fff">{c}</td></tr></table>',
        '<span style="font-size:12px">{c}</span>',
        "<style>.a{{--a\u20ac:0px}}</style><span style='--a:16px;font-size:var(--a)'>{c}</span>",
        "<style>.a{{--/**/x:0px}}</style><span style='--x:16px;font-size:var(--x)'>{c}</span>",
        '<span style="--a/**/b:1;--x:16px;font-size:var(--x, 13px)">{c}</span>',
        "<style>.a{{color:var(--y, #222)}}</style>"
        "<b class=a style='--x:16px;font-size:var(--x)'>{c}</b>",
        "<style>.a{{font-size:var(--s, 13px)}}</style><b class=a>{c}</b>",
        "<style>.a{{font-size:0;font-size:var(--s, 13px)}}</style><b class=a>{c}</b>",
        "<style>.a{{color:var(--c, #222);margin-top:var(--m, 8px)}}</style><p class=a>{c}</p>",
        '<span style="background:linear-gradient(#000,#111), url(x.png);color:#fff">{c}</span>',
        '<span style="background:linear-gradient(rgba(0,0,0,.5), rgba(0,0,0,.5)), url(hero.jpg);'
        'color:#fff">{c}</span>',
        '<span style="background:url(a.png), url(b.png) #000;color:#fff">{c}</span>',
        '<div style="margin-left:108pt"><div style="margin-left:36pt"><p>{c}</p></div></div>',
        '<p style="margin:0in 0in 0in 1.5in;margin-right:.5in">{c}</p>',
        '<blockquote style="margin-left:450pt">{c}</blockquote>',
        '<div style="transform:translateZ(0)">{c}</div>',
        '<svg><text transform="rotate(5 10 10)">{c}</text></svg>',
        '<div style="background:#000"><span style="background:linear-gradient(transparent,'
        'transparent);color:#fff">{c}</span></div>',
        '<div style="background:#000"><span style="background:linear-gradient('
        "rgba(255,255,255,0.5),"
        'rgba(255,255,255,0.5));color:#000">{c}</span></div>',
        '<span style="background:linear-gradient(rgba(0,0,0,.5),rgba(0,0,0,.5)),url(x.png);'
        'color:#fff">{c}</span>',
        '<blockquote style="margin:0px 0px 0px 0.8ex;border-left:1px solid rgb(204,204,204);'
        'padding-left:1ex">{c}</blockquote>',
        '<div style="--s:0px"><p style="--s:13px"><b style="font-size:var(--s)">{c}</b></p></div>',
        '<div style="--s:0px;font-size:0"><p style="--s:13px">'
        '<b style="font-size:var(--s)">{c}</b></p></div>',
        '<div style="--s:13px"><span style="font-size:var(--s)">{c}</span></div>',
        '<div style="--x:16px;font-size:0"><span style="font-size:var(--x)">{c}</span></div>',
        '<span style="--X:16px;font-size:var(--X)">{c}</span>',
        '<div style="background:#223 url(hero.jpg) center/cover">'
        '<div style="background:rgba(0,0,0,0.5)"><h1 style="color:#fff">{c}</h1></div></div>',
        '<div style="background:url(hero.jpg)"><div style="background:rgba(0,0,0,0.5)">'
        '<h1 style="color:#fff">{c}</h1></div></div>',
        '<div style="background:linear-gradient(to bottom, rgba(255,255,255,0), #fff);'
        'color:#333">{c}</div>',
        '<span style="background:linear-gradient(#fff,transparent);color:#888">{c}</span>',
        '<span style="background:linear-gradient(#000,#111);color:rgba(255,255,255,0.5)">'
        "{c}</span>",
        '<span style="background:#000 url(x.png);color:rgba(255,255,255,0.8)">{c}</span>',
        '<span style="background:-webkit-linear-gradient(top,#fff,#eee);color:#333">{c}</span>',
        '<span style="background-image:url(x.png);background-color:#fff;color:#000">{c}</span>',
        '<div style="background:#000">'
        '<span style="background-color:transparent;color:#fff">{c}</span></div>',
        '<div style="background:#000">'
        '<span style="background-color:#fff;color:#000">{c}</span></div>',
        '<div style="transform:translate3d(0,0,0)">{c}</div>',
        '<div style="translate:-50%;position:absolute;left:50%">{c}</div>',
        '<div style="margin:10px auto 150px">{c}</div>',
        '<div style="margin-top:150px;margin-bottom:1200px">{c}</div>',
        '<p style="margin-block:100em 2000px;margin-inline:0 auto">{c}</p>',
        '<div style="width:calc(100% - 20px);overflow:hidden">{c}</div>',
        '<div style="width:calc(100% - 100px);max-width:calc(100% - 1em);overflow:clip">{c}</div>',
        '<span style="background-color:#000;background-image:url(x.png);color:#fff">{c}</span>',
        '<span style="background-image:url(x.png);background-color:#000;color:#fff">{c}</span>',
        '<span style="background:linear-gradient(#000,#222);color:#fff">{c}</span>',
        '<span style="background:#222 linear-gradient(#000,#111);color:#fff">{c}</span>',
        '<span style="dis-o-play:none">{c}</span>',
        '<span style="x-webkit-transform:scale(0);-webkit-font-size:0">{c}</span>',
        '<div style="transform:rotate(45deg) translate(10px, 5px)">{c}</div>',
        '<div style="zoom:1;contain:layout">{c}</div>',
        '<div style="margin:0 auto;padding:0 100px">{c}</div>',
        '<span style="color:windowtext">{c}</span>',
        '<span style="color:windowtext;background:window">{c}</span>',
        '<span style="color:-webkit-link;background:#fff">{c}</span>',
        '<span style="background-color:window;color:#000">{c}</span>',
        '<span style="color:rgba(0,0,0,0.5);background:#fff">{c}</span>',
        '<span style="color:rgb(0 0 0 / 60%)">{c}</span>',
        '<span style="color:#fff;background:rgba(0,0,0,0.5)">{c}</span>',
        '<div style="background:#000"><b style="color:#fff">{c}</b></div>',
        '<div style="background:rgba(0,0,0,0.5)"><b style="color:#000">{c}</b></div>',
        '<div style="background:#fff"><b>{c}</b></div>',
        '<div style="background:white;color:inherit">{c}</div>',
        '<div style="background:#000 url(x.png)"><b style="color:#fff">{c}</b></div>',
        '<div style="background:#eee"><p style="color:#333"><span>{c}</span></p></div>',
        '<span style="-webkit-text-fill-color:#000;background:#fff">{c}</span>',
        '<span style="-webkit-text-fill-color:currentcolor;color:#000">{c}</span>',
        '<span style="background-clip:padding-box;background:#000;color:#fff">{c}</span>',
        '<table bgcolor="#ffffff"><tr><td>{c}</td></tr></table>',
        '<table bgcolor="#ffffff"><tr><td><font color="#333333">{c}</font></td></tr></table>',
        '<span style="background:url(a.png) 0 0 no-repeat, url(b.png) #000;color:#fff">{c}</span>',
        '<span style="position:absolute;left:-50px">{c}</span>',
        '<span style="position:absolute;left:50%">{c}</span>',
        '<span style="position:absolute;top:-1cm;left:1in">{c}</span>',
        '<span style="position:absolute;top:-5em;left:50%">{c}</span>',
        '<div style="margin:0 auto">{c}</div>',
        '<div style="margin:10px 20px 0 -15px">{c}</div>',
        '<div style="margin-left:auto;margin-top:-20px">{c}</div>',
        '<div style="margin:1em 5%">{c}</div>',
        '<div style="inset:0;position:absolute">{c}</div>',
        '<div style="transform:rotate(45deg)">{c}</div>',
        '<div style="transform:scale(1.5) translateX(10px)">{c}</div>',
        '<div style="transform:scale(0.5)">{c}</div>',
        '<div style="transform:translate(-50%, -50%)">{c}</div>',
        '<div style="transform:none">{c}</div>',
        '<div style="scale:1.2;translate:10px 5px;rotate:3deg">{c}</div>',
        '<div style="clip:auto;clip-path:none">{c}</div>',
        '<div style="content-visibility:visible">{c}</div>',
        '<div style="content-visibility:auto">{c}</div>',
        '<div style="height:20px;overflow:hidden">{c}</div>',
        '<div style="height:0;overflow:visible">{c}</div>',
        '<div style="height:0">{c}</div>',
        '<div style="overflow:hidden">{c}</div>',
        '<div style="width:50%;max-width:600px;overflow:auto">{c}</div>',
        '<span style="font-size:0.8em">{c}</span>',
        '<span style="font-size:80%">{c}</span>',
        '<span style="font-size:1rem">{c}</span>',
        '<span style="font-size:0.75ex">{c}</span>',
        '<span style="mso-hide:none">{c}</span>',
        '<span style="color:hsl(0 0% 0%);background:#fff">{c}</span>',
        '<span style="color:hsl(0,0%,100%);background:#000">{c}</span>',
        '<span style="color:hwb(0 0% 100%);background:#fff">{c}</span>',
        '<span style="color:navy;background:#fff">{c}</span>',
        '<span style="color:rgb(0 0 0 / 50%);background:#fff">{c}</span>',
        '<span style="color:rgb(100% 0% 0%);background:white">{c}</span>',
        '<span style="color:inherit;background:inherit">{c}</span>',
        '<span style="color:currentcolor;background:initial">{c}</span>',
        '<span style="color:initial;background:unset">{c}</span>',
        '<span style="background:#000 url(x.png) no-repeat center / cover;color:#fff">{c}</span>',
        '<span style="background:url(x.png) 0 0 / 100% auto repeat-x #000;color:#fff">{c}</span>',
        '<span style="background:url(a.png), url(b.png) #000;color:#fff">{c}</span>',
        '<span style="background:#000 none;color:#fff">{c}</span>',
        '<span style="background:linear-gradient(to right, #fff, #000);color:#888">{c}</span>',
        '<span style="background:-webkit-linear-gradient(top, #fff, #000);color:#888">{c}</span>',
        '<table bgcolor="#000"><tr><td><font color="ffffff">{c}</font></td></tr></table>',
        '<table bgcolor="000000"><tr><td><font color="#fff">{c}</font></td></tr></table>',
        '<table bgcolor="transparent"><tr><td><font color="">{c}</font></td></tr></table>',
        '<span style="display:block;opacity:1">{c}</span>',
        '<div style="max-height:0">{c}</div>',
        "<style>.h{{display:none}}</style><span class='shown'>{c}</span>",
        "<style>@media (max-width:480px){{.d{{display:none}}}}</style><b class='d'>{c}</b>",
        "<style>div span{{display:none}}</style><div><span>{c}</span></div>",
        '<div style="font-size:0"><div style="font-size:13px">{c}</div></div>',
        '<div style="font:0/0 a"><div style="font-size:14px">{c}</div></div>',
        '<div style="visibility:hidden"><span style="visibility:visible">{c}</span></div>',
        '<div style="visibility:hidden"><span style="visibility:initial">{c}</span></div>',
        '<div style="font-size:0"><span style="font-size:large">{c}</span></div>',
        '<div style="font-size:0"><span style="font-size:13px">{c}</span></div>',
        '<div style="font-size:0"><span style="font-size:1e1px">{c}</span></div>',
        '<span style="font-size:1em">{c}</span>',
        '<span style="font-size:1ex">{c}</span>',
        '<span style="font-size:calc(12px)">{c}</span>',
        '<span style="font-size:2vw">{c}</span>',
        '<span style="font-size:1.2cqw">{c}</span>',
        '<p style="font-size:2px;font-size:calc(14px*1.2);transform:scale(.6)">{c}</p>',
        '<p style="font-size:2px;font-size:max(14px,0vw);transform:scale(.6)">{c}</p>',
        '<span style="font-size:clamp(14px,2vw,18px)">{c}</span>',
        '<span style="font-size:clamp(14px,calc(1vw + 8px),20px)">{c}</span>',
        '<span style="font-size:clamp(16px,'
        'calc(16px + 8 * ((100vw - 320px) / 880)),24px)">{c}</span>',
        '<span style="font-size:clamp(16px,1vw * 2,32px)">{c}</span>',
        '<span style="font-size:clamp(14px,1vw + 1vh + 8px,20px)">{c}</span>',
        '<span style="font-size:clamp(16px,-1vw + 20px,32px)">{c}</span>',
        '<span style="font-size:clamp(14px,2vw + 1%,20px)">{c}</span>',
        '<span style="font-size:clamp(14px,2vw,calc(20px))">{c}</span>',
        '<span style="font-size:clamp(12pt,2vw,18pt)">{c}</span>',
        '<span style="font-size:clamp(14px,2vw * 2,20px)">{c}</span>',
        '<span style="font-size:clamp(0.5in,2vw,2in)">{c}</span>',
        '<p style="font-size:2px;font-size:clamp(14px,'
        'calc(1vw + 8px),20px);transform:scale(.6)">{c}</p>',
        '<div style="font-size:clamp(16px,calc(1vw + 8px),32px);letter-spacing:.05em">'
        '<p style="font-size:14px">{c}</p></div>',
        '<span style="font-size:clamp(16px,calc(2vw + 1ex),24px)">{c}</span>',
        '<span style="font-size:clamp( 16px , 4vw , 32px )">{c}</span>',
        '<div style="font-size:clamp(16px,calc(2vw + 1ex),24px)">'
        '<p style="font-size:14px">{c}</p></div>',
        '<div style="font-size:clamp(16px,calc(2vw + 1ex),24px);letter-spacing:.5em">'
        '<p style="font-size:14px">{c}</p></div>',
        '<div style="font-size:clamp(14px,2vw + 1%,20px);letter-spacing:.05em">'
        '<p style="font-size:14px">{c}</p></div>',
        '<span style="font-size:clamp(16px,calc(1vw*1e20*1e5*0 + 20px),24px)">{c}</span>',
        '<span style="font-size:clamp(16px,4vw,32px)">{c}</span>',
        '<span style="font-size:clamp(14px,1.5vw + 8px,20px)">{c}</span>',
        '<span style="font-size:clamp(16px,2vw + 1rem,32px)">{c}</span>',
        '<span style="font:clamp(14px,2vw,18px) Arial">{c}</span>',
        '<p style="font-size:16px;font-size:clamp(14px,2vw,18px)">{c}</p>',
        '<body style="font-size:clamp(16px,4vw,32px)"><p>{c}</p></body>',
        '<h1 style="font-size:clamp(20px,4vw,40px);letter-spacing:-.02em">{c}</h1>',
        '<div style="font-size:clamp(16px,4vw,32px);letter-spacing:.05em">'
        '<p style="font-size:14px">{c}</p></div>',
        '<div style="font-size:clamp(14px,2vw,18px);letter-spacing:.1em"><p>{c}</p></div>',
        '<div style="font-size:min(1e999px,100px);letter-spacing:.02em">'
        '<p style="font-size:14px">{c}</p></div>',
        '<p style="font-size:2px;font-size:calc(14px + 0px);transform:scale(.6)">{c}</p>',
        '<div style="font-size:40px;letter-spacing:.02em"><p style="font-size:14px">{c}</p></div>',
        '<span style="font-size:calc(2 * (7px + 1px))">{c}</span>',
        '<span style="padding:var(--x)">{c}</span>',
        '<span style="--font-size:0;--opacity:0;font-size:12px">{c}</span>',
        '<span style="padding-left:env(safe-area-inset-left)">{c}</span>',
        '<span style="font-size:-webkit-calc(12px)">{c}</span>',
        '<span style="font:calc(12px) a">{c}</span>',
        '<span style="opacity:calc(50%)">{c}</span>',
        '<span style="opacity:calc(0.5)">{c}</span>',
        '<span style="font-size:max(12px,0px)">{c}</span>',
        '<span style="font-size:clamp(10px,1em,20px)">{c}</span>',
        '<span style="opacity:1e-1">{c}</span>',
        '<span style="opacity:calc(1)">{c}</span>',
        '<span style="opacity:50%">{c}</span>',
        '<span style="position:absolute;left:-1e2px">{c}</span>',
        '<div style="font-size:0"><span style="font-size:12pt">{c}</span></div>',
        '<div style="font-size:0"><span style="font-size:0.2in">{c}</span></div>',
        '<div style="font-size:0"><span style="font-size:initial">{c}</span></div>',
        '<td style="font-size:0"><span style="font-size:12px;font-size:13px">{c}</span></td>',
        '<style>.a{{font-size:12px}}</style><div style="font-size:0"><b class=a>{c}</b></div>',
        '<td background="https://example.com/b.png" bgcolor="#000" style="color:#fff">{c}</td>',
        "<style>span#x{{font-size:0}}</style><div id=x>{c}</div>",
        "<style>span#x{{visibility:hidden}}</style><b id=x>{c}</b>",
        "<style>#x{{font-size:14px}}span#x{{font-size:0}}</style><div id=x>{c}</div>",
        "<style>.a.b{{font-size:0}}</style><span class=a>{c}</span>",
        "<style>div .x{{font-size:0}}</style><span class=x>{c}</span>",
        "<style>.a#x{{font-size:0}}</style><span id=x class=a>{c}</span>",
        "<style>#x.a{{font-size:0}}</style><span id=x class=a>{c}</span>",
        "<style>span.a.b{{font-size:0}}</style><span class='a b'>{c}</span>",
        "<style>input[type=text]{{font-size:0}}</style><span type=text>{c}</span>",
        "<style>span:first-child{{font-size:0}}</style><span>{c}</span>",
        "<style>div > .x{{font-size:0}}</style><div><span class=x>{c}</span></div>",
        "<style>.h{{font-size:0}}.v{{font-size:14px}}</style><span class='h v'>{c}</span>",
        "<style>.h{{font-size:0}}.v{{font-size:14px}}</style><span class='v h'>{c}</span>",
        "<style>.h{{visibility:hidden}}.v{{visibility:visible}}</style>"
        "<span class='v h'>{c}</span>",
        "<style>span.h{{font-size:0}}span.v{{font-size:14px}}</style><span class='v h'>{c}</span>",
        "<style>.h{{font-size:0}}.v{{font-size:14px}}</style>"
        "<div class=h><b class='h v'>{c}</b></div>",
        "<style>.h{{font-size:0}}#i{{font-size:14px}}</style><span id=i class=h>{c}</span>",
        "<style>span{{font-size:0}}.v{{font-size:14px}}</style><span class=v>{c}</span>",
        "<style>.h{{font-size:0 !important}}.v{{font-size:14px !important}}</style>"
        "<span class='h v'>{c}</span>",
        "<style>.v{{font-size:14px !important}}.h{{font-size:0}}</style>"
        "<span class='h v'>{c}</span>",
        '<span style="background:linear-gradient(#fff,#000);color:#888">{c}</span>',
        '<span style="background:linear-gradient(#fff,blue);color:#333">{c}</span>',
        '<div style="color:#fff"><span style="color:#000">{c}</span></div>',
        '<div style="background:#000">'
        '<span style="background:transparent;color:#fff">{c}</span></div>',
        '<span style="background:#000 url(x.png);color:#fff">{c}</span>',
        '<span style="background:linear-gradient(#000,#111);color:#fff">{c}</span>',
        '<table bgcolor="#000"><tr><td><font color="#fff">{c}</font></td></tr></table>',
        "<dialog open>{c}</dialog>",
        "<style>.f{{color:red}}</style><b class='f'>{c}</b>",
        "<span style=\"background:#fff url('a;b.png');color:red\">{c}</span>",
        "<span style=\"background:#fff url( 'x.png' );color:red\">{c}</span>",
        "<style>.h{{background:#fff url(a.png)}}.k{{display:none}}</style><b class=h>{c}</b>",
        "<style>.h{{font-size:0}}</style><b class=h style='font-size:13px !important'>{c}</b>",
        "<style>.h{{font-size:0 !important}}</style>"
        "<b class=h style='font-size:13px !important'>{c}</b>",
        "<style>.h{{color:#fff}}</style><b class=h style='color:#000 !important'>{c}</b>",
        '<span style="font-size:0 !important;font-size:13px !important">{c}</span>',
        '<span style="font-size:13px !important;font-size:0">{c}</span>',
        '<span style="background:#000 url(x.png);color:#fff">{c}</span>',
        '<span style="background:url(x.png) #000;color:#fff">{c}</span>',
        "<style>.h{{background:#000 !important}}</style>"
        "<b class=h style='background:#fff;color:#fff'>{c}</b>",
    ],
)
def test_visible_content_is_kept(visible: str) -> None:
    html = visible.replace("{{", "{").replace("}}", "}").replace("{c}", CANARY)
    assert _text(html) == CANARY


@pytest.mark.parametrize(
    ("body", "shown"),
    [
        ('<body text="#ffffff" bgcolor="#ffffff">{c}</body>', False),
        ('<body text="ffffff" bgcolor="white">{c}</body>', False),
        ('<body text="#ffffff" bgcolor="#000000">{c}</body>', True),
        ('<body text="#000000" bgcolor="#ffffff">{c}</body>', True),
        ('<body text="#ffffff">{c}</body>', False),
    ],
)
def test_body_text_attribute_is_a_text_colour(body: str, shown: bool) -> None:
    result = _text(f"<html>{body.replace('{c}', CANARY)}</html>")
    assert (result == CANARY) is shown
    assert shown or result == ""


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        ("<details><summary>S</summary>X<b>Y</b>Z</details>", "S"),
        ("<details><summary>S</summary>X</details>after", "S\nafter"),
        ("<details><summary><b>S</b> t</summary>X</details>", "S t"),
        ("<details open><summary>S</summary>X<b>Y</b></details>", "S\nXY"),
        ('<details open="false"><summary>S</summary>X</details>', "S\nX"),
        ("<details><p>X</p><summary>S</summary><p>Y</p></details>", "S"),
        ("<p>a</p><details><summary>S</summary>X</details><p>b</p>", "a\n\nS\n\nb"),
    ],
)
def test_closed_details_shows_only_its_first_summary(html: str, expected: str) -> None:
    result = html_to_text(html)
    assert result.text == expected
    assert (NOTE_HIDDEN in result.notes) == ("X" not in expected)


@pytest.mark.parametrize(
    "html",
    [
        "<head><noscript>{c}</noscript></head>",
        "<head><noscript><p>{c}</p></noscript></head>",
        "<head><title>t</title><noscript><style>p{{x:y}}</style>{c}</noscript></head>",
        "<head><title>{c}</title><meta name=d content='{c}'></head>",
    ],
)
def test_head_content_is_removed_and_noted(html: str) -> None:
    head = html.replace("{c}", CANARY).replace("{{", "{")
    result = html_to_text(f"<html>{head}<body><p>body</p></body></html>")
    assert result.text == "body"
    assert NOTE_STRUCTURE in result.notes


@pytest.mark.parametrize(
    ("style", "kept"),
    [
        ("background:url(https://example.com/x.png);color:#fff", False),
        ("background-image:url(https://example.com/x.png);color:#ffffff", False),
        ("background:url(https://example.com/x.png);color:#000", True),
        ("background:url(https://example.com/x.png);color:#7f7f7f", True),
        ("background:#000 url(https://example.com/x.png);color:#fff", True),
        ("background:#000 url(https://example.com/x.png);color:#000", False),
        ("background:#fff url(https://example.com/x.png);color:#fff", False),
        ("background:url(https://example.com/x.png);background-color:#000;color:#fff", True),
    ],
)
def test_an_image_without_a_fallback_colour_is_compared_as_white(style: str, kept: bool) -> None:
    result = html_to_text(f'<p>a</p><span style="{style}">{CANARY}</span>')
    assert (CANARY in result.text) is kept
    assert (NOTE_HIDDEN in result.notes) is not kept


@pytest.mark.parametrize(("color", "kept"), [("#fff", False), ("#000", True)])
def test_an_image_cleared_by_a_later_declaration_still_covers_the_inherited_backdrop(
    color: str, kept: bool
) -> None:
    image = "background-image:url(https://example.com/x.png);background-image:none"
    html = f'<div style="background:#000"><span style="{image};color:{color}">{CANARY}</span></div>'
    assert (CANARY in html_to_text(html).text) is kept


@pytest.mark.parametrize(
    "html",
    [
        "<noscript>{c}</noscript>",
        "<noscript><p>{c}</p></noscript>",
        "<div><noscript><span>{c}</span></noscript></div>",
        "<audio>{c}</audio>",
        "<video>{c}</video>",
        "<video><source src='x.mp4'><track src='x.vtt'>{c}</video>",
        "<video src='x.mp4'><p>{c}</p></video>",
    ],
)
def test_noscript_and_media_fallback_content_is_shown(html: str) -> None:
    result = html_to_text(html.replace("{c}", CANARY))
    assert result.text == CANARY
    assert result.notes == ()


def test_a_video_fallback_link_is_kept() -> None:
    html = '<video src="x.mp4"><a href="https://example.com/v">Watch the video</a></video>'
    assert html_to_text(html).text == "Watch the video (https://example.com/v)"


@pytest.mark.parametrize(
    ("attributes", "shown"),
    [
        ('link="#ffffff" bgcolor="#ffffff"', False),
        ('vlink="#ffffff" bgcolor="#ffffff"', False),
        ('alink="white" bgcolor="#ffffff"', False),
        ('link="ffffff" bgcolor="white"', False),
        ('link="#0000ff" vlink="#ffffff" bgcolor="#ffffff"', False),
        ('link="#000000" bgcolor="#ffffff"', True),
        ('link="#0000ff"', True),
        ('link="#ffffff" text="#ffffff" bgcolor="#000000"', True),
        ("", True),
    ],
)
def test_body_link_attributes_colour_the_text_of_an_anchor(attributes: str, shown: bool) -> None:
    html = f'<html><body {attributes}><a href="https://example.com/x">{CANARY}</a></body></html>'
    assert (CANARY in html_to_text(html).text) is shown


def test_an_anchor_with_its_own_colour_ignores_the_body_link_attributes() -> None:
    html = (
        '<body link="#ffffff" bgcolor="#ffffff"><a href="https://example.com/x" '
        f'style="color:#000">{CANARY}</a><a name="n">{CANARY}2</a></body>'
    )
    text = html_to_text(html).text
    assert CANARY in text
    assert f"{CANARY}2" in text


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        ("<select><option selected>Choice A</option><option>B</option></select>", "Choice A"),
        ("<select><option>First</option><option>B</option></select>", "First"),
        ("<select><option>A</option><option selected>Second</option></select>", "Second"),
        (
            "<select><optgroup label=g><option>A</option><option selected>S</option></optgroup>"
            "<option>C</option></select>",
            "S",
        ),
        ("<select>text<option>A</option>tail<option>B</option></select>after", "Aafter"),
        ("<select></select>after", "after"),
        ("<select><b>S</b><option>x</option></select>", "x"),
        ("<select><option>x</option><hr>S</select>", "x"),
        ("<select><optgroup><b>S</b><option>x</option></optgroup></select>", "x"),
        ("<select><option selected>S</option><option selected>x</option></select>", "x"),
        ('<select><option label="x">S</option></select>', "x"),
        ('<select><option label="x"><b>S</b></option></select>', "x"),
        ('<select><option label="">S</option></select>', "S"),
        ("<select><option>A</option>tail<optgroup>text</optgroup></select>", "A"),
    ],
)
def test_a_select_shows_its_selected_or_first_option_only(html: str, expected: str) -> None:
    assert html_to_text(html).text == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        ("<svg><text>A</text></svg>", "A"),
        ("<svg><text>A<tspan>B</tspan></text></svg>", "AB"),
        ("<svg><g><a><text>A</text></a></g></svg>", "A"),
        ("<svg><text><textPath>A</textPath></text></svg>", "A"),
        ('<svg><foreignObject width="100" height="20"><p>A</p></foreignObject></svg>', "A"),
        ('<svg><foreignObject style="width:100px;height:2em"><p>A</p></foreignObject></svg>', "A"),
        ('<svg width="100" height="20" viewBox="0 0 100 20"><text>A</text></svg>', "A"),
        ('<svg width="10px" height="10" viewBox="0,0,10,10"><text fill="#000">A</text></svg>', "A"),
        ('<svg><text transform="translate(10, 20) rotate(5)">A</text></svg>', "A"),
        ('<svg><text transform="translate(10 20) scale(1.5)">A</text></svg>', "A"),
        ('<svg style="fill:#000"><text>A</text></svg>', "A"),
        ("<svg><switch><text>A</text><text>B</text></switch></svg>", "A"),
        ('<svg width="100" height="20"><text>A</text></svg>', "A"),
        ('<svg width="100%"><text opacity="1" display="inline">A</text></svg>', "A"),
        ('<svg><text font-size="12" transform="rotate(5deg)">A</text></svg>', "A"),
        ("<p>a</p><svg><path d='M0 0'/></svg><p>b</p>", "a\n\nb"),
    ],
)
def test_svg_draws_only_character_data_under_text_elements(html: str, expected: str) -> None:
    assert html_to_text(html).text == expected


def test_outlook_personal_compose_style_is_visible() -> None:
    html = (
        "<style>span.EmailStyle17{color:windowtext}</style>"
        "<p><span class=EmailStyle17>Thanks, see you Monday.</span></p>"
        '<p><span style="color:windowtext">From: user@example.com</span></p>'
    )
    result = html_to_text(html)
    assert result.text == "Thanks, see you Monday.\n\nFrom: user@example.com"
    assert NOTE_HIDDEN not in result.notes


@pytest.mark.parametrize(
    "html",
    [
        '<p>a</p><span aria-hidden="true">{c}</span><p>b</p>',
        '<div aria-hidden="true" class="x" id="y">{c}</div>',
        "<span aria-hidden=true style='color:#000'>{c}</span>",
        '<div role="presentation" aria-hidden="TRUE" lang="en"><b>{c}</b></div>',
    ],
)
def test_aria_hidden_content_is_kept_and_not_noted(html: str) -> None:
    """T-04 lists no aria-hidden: assistive-technology hiding still shows to sighted readers."""
    result = html_to_text(html.replace("{c}", CANARY))
    assert CANARY in result.text
    assert NOTE_HIDDEN not in result.notes
    assert result.notes == ()


@pytest.mark.parametrize(
    "style",
    [
        "color:rgb(1e308%,0,0)",
        "background:rgb(1e308% 0 0)",
        "color:hsl(1e999 0% 0%)",
        "color:rgb(0 0 0 / 1e999)",
        "-webkit-text-fill-color:rgb(1e308% 0 0)",
    ],
)
def test_a_non_finite_colour_does_not_blank_the_mail(style: str) -> None:
    result = html_to_text(f'<p>legit</p><p style="{style}">x</p>')
    assert NOTE_PARSE_FAILED not in result.notes
    assert result.text.startswith("legit")
    assert "x" not in result.text
    assert NOTE_HIDDEN in result.notes


@pytest.mark.parametrize(
    "html",
    [
        '<span style="--s:13px;font-size:var(--s)">{c}</span>',
        '<span style="font-size:var(--undeclared, 13px)">{c}</span>',
        '<span style="color:var(--c, #000);background:#fff">{c}</span>',
        '<span style="--c:#000;color:var(--c);background:#fff">{c}</span>',
        '<span style="--bg:#fff;--fg:#000;color:var(--fg);background:var(--bg)">{c}</span>',
        '<span style="position:absolute;left:var(--x, 10px)">{c}</span>',
        '<span style="margin:var(--m, 0) auto">{c}</span>',
        '<span style="opacity:var(--o, 1)">{c}</span>',
        '<span style="--s:1px;font-size:12px">{c}</span>',
    ],
)
def test_a_variable_that_resolves_to_something_visible_is_kept(html: str) -> None:
    assert _text(html.replace("{{", "{").replace("}}", "}").replace("{c}", CANARY)) == CANARY


@pytest.mark.parametrize(
    "html",
    [
        '<span style="--a:var(--b);--b:13px;font-size:var(--a)">{c}</span>',
        '<span style="font-size:var(--u, var(--v, 14px))">{c}</span>',
        '<span style="--a:1px;font-size:var(--u, var(--a))">{c}</span>',
        "<style>.a{{--s:14px}}</style><span class=a style='font-size:var(--s)'>{c}</span>",
        "<style>.a{{--s:13px}}</style><div class=a><p style='font-size:var(--s)'>{c}</p></div>",
        "<style>.a{{--s:13px !important}}</style>"
        "<span class=a style='--s:0px;font-size:var(--s)'>{c}</span>",
        "<style>.a{{--x:0px}}</style>"
        '<div style="--x:16px;font-size:0">'
        '<span class=a style="font-size:var(--x)">{c}</span></div>',
        "<style>#i{{--x:0px}}</style>"
        '<div style="--x:16px;font-size:0"><span id=i style="font-size:var(--x)">{c}</span></div>',
        "<style>div{{--x:0px}}</style><div style='--x:16px;font-size:0'>"
        "<span style='font-size:var(--x)'>{c}</span></div>",
        '<span style="--\\78:16px;font-size:var(--x, 13px)">{c}</span>',
        '<span style="--x:16px;font-size:var(--\\78, 13px)">{c}</span>',
        '<span style="--x:16px;font-size:v\\61r(--x)">{c}</span>',
        '<span style="--x:' + "1" * 300 + 'px;font-size:var(--x, 13px)">{c}</span>',
        '<span style="font-size:var(--x, ' + "1" * 300 + 'px)">{c}</span>',
        "<style>html{{--s:13px}}.a{{font-size:var(--s);font-size:0}}</style><b class=a>{c}</b>",
        "<style>html{{--s:13px}}.a{{font-size:0}}.a{{font-size:var(--s)}}.a{{font-size:0}}</style>"
        "<b class=a>{c}</b>",
        "<style>html{{--s:13px}}.a{{font-size:var(--s)}}</style><b class=a>{c}</b>",
        "<style>html{{--s:13px}}.a{{font-size:var(--s, 13px)}}</style><b class=a>{c}</b>",
        "<style>:root{{--s:13px}}</style><div style='font-size:var(--s)'>{c}</div>",
        "<style>body{{--s:13px}}</style><div><p style='font-size:var(--s)'>{c}</p></div>",
        "<style>.a{{--s:0px}}.b{{font-size:var(--s, 13px)}}</style><b class=b>{c}</b>",
        "<style>.a{{font-size:var(--s, 13px)}}</style><b class=a style='--s:13px'>{c}</b>",
        "<style>.a{{font-size:var(--s, var(--t, 13px))}}</style><b class=a>{c}</b>",
        "<style>.a{{font-size:var(--s)}}</style><b class=a style='--s:13px'>{c}</b>",
        "<style>.a{{color:var(--c)}}</style><b class=a style='--c:#000'>{c}</b>",
        "<style>.a{{--\\78:0px}}</style><span style='--x:16px;font-size:var(--x)'>{c}</span>",
        "<style>.a{{--x/**/y:0px}}</style><span style='--x:16px;font-size:var(--x)'>{c}</span>",
        '<span style="--x\\:y:1;--z:16px;font-size:var(--z)">{c}</span>',
        "<style>.a{{font-size:var(--s, 13px)}}</style><b class=a style='--\\73:0px'>{c}</b>",
        "<style>.a{{font-size:var(--s, 13px)}}</style><b class=a style='\\2d\\2d s:0px'>{c}</b>",
        "<style>@media print{{.a{{--x\\:y:1}}}}</style>"
        "<span style='--z:16px;font-size:var(--z)'>{c}</span>",
        '<style>.a{{content:"}}";--x:0px}}</style>'
        '<p class=a style="font-size:var(--x, 16px)">{c}</p>',
        "<style>.a{{content:'}}'; --d:none}}</style>"
        '<p class=a style="display:var(--d, block)">{c}</p>',
        "<style>.a{{background:url(a}}b.png);--x:0px}}</style>"
        "<span style='font-size:var(--x, 16px)'>{c}</span>",
        '<style>.a{{content:"{{";--x:0px}}</style>'
        '<span style="font-size:var(--x, 16px)">{c}</span>',
        "<style>.a{{--x /**/ :0px}}</style><span style='font-size:var(--x, 16px)'>{c}</span>",
        "<style>.a{{color:red}}@PrOpErTy --q{{syntax:'*'}}</style>"
        "<span style='--x:16px;font-size:var(--x)'>{c}</span>",
        "<style>@media print{{@property --q{{syntax:'*'}}}}</style>"
        "<span style='--x:16px;font-size:var(--x)'>{c}</span>",
        "<style>@import url(a.css);@property --q{{syntax:'*'}}</style>"
        "<span style='--x:16px;font-size:var(--x)'>{c}</span>",
        '<style>@charset "utf-8";@property --q{{syntax:"*"}}</style>'
        "<span style='--x:16px;font-size:var(--x)'>{c}</span>",
        "<style>@layer a;@property --q{{syntax:'*'}}</style>"
        "<span style='--x:16px;font-size:var(--x)'>{c}</span>",
        "<style>.a{{width:100px\\9}}</style><span style='--x:16px;font-size:var(--x)'>{c}</span>",
        "<style>.a{{--\u00e9:0px}}</style><span style='--x:16px;font-size:var(--x)'>{c}</span>",
        "<style>.a{{--\U0001f600:0px}}</style>"
        "<span style='font-size:var(--\U0001f600, 16px)'>{c}</span>",
        "<style>.a{{--d\u00b7:0px}}</style><span style='font-size:var(--d\u00b7, 16px)'>{c}</span>",
        "<span style='--d\u00b7:0px;font-size:var(--d\u00b7, 16px)'>{c}</span>",
        "<span style='--\U0001f600:16px;font-size:var(--\U0001f600)'>{c}</span>",
        "<style>.a{{--a\x00b:0px}}</style><span style='--x:16px;font-size:var(--x)'>{c}</span>",
        "<span style='--a\ufffdb:16px;font-size:var(--a\x00b)'>{c}</span>",
        "<style>.a{{--a\x00b:0px}}</style>"
        "<span style='--a\ufffdb:16px;font-size:var(--a\ufffdb)'>{c}</span>",
        "<style>.a{{--\U0001f600:0px}}</style><span style='--x:16px;font-size:var(--x)'>{c}</span>",
        "<style>.a{{\uff0d\uff0dx:0px}}</style>"
        "<span style='--x:16px;font-size:var(--x)'>{c}</span>",
        "<style>.a{{--a\u2212b:0px}}</style><span style='--x:16px;font-size:var(--x)'>{c}</span>",
        "<div style='--a\x00b:0px'><span style='--x:16px;font-size:var(--x)'>{c}</span></div>",
        "<div style='\uff0d\uff0dx:0px'><span style='--x:16px;font-size:var(--x)'>{c}</span></div>",
        "<style>.a{{--x:0px}}</style><p class=a style='font-size:var(--x, 16px)'>{c}</p>",
        '<span style="--s:0px;font-size:var(--s)">{c}</span>',
        '<span style="font-size:var(--undeclared, 0px)">{c}</span>',
        '<span style="font-size:var(--undeclared)">{c}</span>',
        '<span style="--w:#fff;color:var(--w);background:#fff">{c}</span>',
        '<span style="color:var(--w, #fff);background:#fff">{c}</span>',
        '<span style="--bg:#fff;background:var(--bg);color:#fff">{c}</span>',
        "<style>.a{{--s:0px}}.b{{--s:13px}}</style>"
        "<span class=a style='font-size:var(--s)'>{c}</span>",
        '<span style="--a:var(--b);--b:var(--a);font-size:var(--a)">{c}</span>',
        '<span style="--s:13px;font-size:var(s)">{c}</span>',
        '<span style="font-size:env(x, 13px)">{c}</span>',
        '<span style="--s:var(--s, 13px);font-size:var(--s)">{c}</span>',
        '<span style="position:absolute;left:var(--x, -9999px)">{c}</span>',
        '<span style="margin-left:var(--m, 2001px)">{c}</span>',
        '<span style="--o:0;opacity:var(--o, 1)">{c}</span>',
    ],
)
def test_a_variable_that_cannot_resolve_or_hides_stays_hidden(html: str) -> None:
    result = html_to_text(html.replace("{{", "{").replace("}}", "}").replace("{c}", CANARY))
    assert result.text == ""
    assert NOTE_HIDDEN in result.notes


def test_a_link_shows_on_white_and_on_a_contrasting_backdrop() -> None:
    for backdrop in ("#ffffff", "#000000", "#00ff00"):
        html = (
            f'<div style="background:{backdrop}"><a href="https://example.com/">{CANARY}</a></div>'
        )
        text = html_to_text(html).text
        # a link with no colour of its own is read as the inherited, black text: on black it stays
        # hidden, which may be more than a browser hides (it paints the link blue)
        assert (CANARY in text) is (backdrop != "#000000"), backdrop


UNKNOWN_BACKDROPS = (
    "var(--x)",
    "linear-gradient(foo)",
    "currentcolor",
    "image-set(url(a.png) 1x)",
)
LINK = '<a href="https://example.com/">'


@pytest.mark.parametrize("backdrop", UNKNOWN_BACKDROPS)
@pytest.mark.parametrize("inner", ["#0000ee", "#551a8b", "#123456"])
def test_a_link_descendant_on_a_link_colour_is_hidden_over_an_unknown_backdrop(
    backdrop: str, inner: str
) -> None:
    html = (
        f'<body vlink="#123456"><div style="background:{backdrop}">{LINK}'
        f'<span style="background:{inner}">{CANARY}</span></a></div></body>'
    )
    result = html_to_text(html)
    assert CANARY not in result.text
    assert NOTE_HIDDEN in result.notes


@pytest.mark.parametrize("backdrop", UNKNOWN_BACKDROPS)
def test_link_text_over_an_unknown_backdrop_is_hidden(backdrop: str) -> None:
    html = f'<div style="background:{backdrop}">{LINK}{CANARY}<b>{CANARY}</b></a></div>'
    result = html_to_text(html)
    assert CANARY not in result.text
    assert NOTE_HIDDEN in result.notes


def test_a_nested_link_on_its_own_backdrop_over_an_unknown_one_is_kept() -> None:
    html = (
        f'<div style="background:var(--x)">{LINK}<div style="background:#ffffff">'
        f'<a href="https://example.com/b">{CANARY}</a></div></a></div>'
    )
    assert CANARY in html_to_text(html).text


@pytest.mark.parametrize("backdrop", UNKNOWN_BACKDROPS)
@pytest.mark.parametrize("inner", ["#ff6600", "#ffffff"])
def test_a_link_descendant_on_its_own_backdrop_over_an_unknown_one_is_kept(
    backdrop: str, inner: str
) -> None:
    html = (
        f'<div style="background:{backdrop}">{LINK}'
        f'<span style="background:{inner}">{CANARY}</span></a></div>'
    )
    assert CANARY in html_to_text(html).text


@pytest.mark.parametrize("inner", ["#0000ee", "#551a8b", "#123456"])
def test_a_link_descendant_on_a_link_colour_is_hidden_over_a_known_backdrop(inner: str) -> None:
    html = (
        f'<body vlink="#123456"><div style="background:#ffffff">{LINK}'
        f'<span style="background:{inner}">{CANARY}</span></a></div></body>'
    )
    assert CANARY not in html_to_text(html).text


@pytest.mark.parametrize(
    ("backdrop", "inner"),
    [
        ("#ffffff", CANARY),
        ("#00ff00", CANARY),
        ("#ffffff", f'<span style="background:#00ff00">{CANARY}</span>'),
        ("#ffffff", f'<span style="color:#000">{CANARY}</span>'),
        ("#ffffff", f"<b>{CANARY}</b>"),
    ],
)
def test_a_link_over_a_known_backdrop_is_unchanged(backdrop: str, inner: str) -> None:
    html = f'<div style="background:{backdrop}">{LINK}{inner}</a></div>'
    assert CANARY in html_to_text(html).text


def test_a_link_fill_matching_the_backdrop_is_hidden() -> None:
    link = '<a href="https://example.com/" style="color:#000;-webkit-text-fill-color:#fff">'
    assert CANARY in html_to_text(f'<div style="background:#00ff00">{link}{CANARY}</a></div>').text
    assert CANARY not in html_to_text(f'<div style="background:#fff">{link}{CANARY}</a></div>').text
    unknown = f'<div style="background:var(--x)">{link}{CANARY}</a></div>'
    assert CANARY not in html_to_text(unknown).text


def _variable_flood(declarations: int, own: bool = False) -> str:
    """One style sheet with a 16-step chain of 4000-character fallbacks, and ``<b>`` elements
    that fill the part with declarations reading its head (the L-13 attack on var()). With
    ``own`` every element declares a custom property too, so none shares a scope's memo."""
    chain = ";".join(f"--a{i}:var(--a{i + 1}, {'x' * 4000})" for i in range(16))
    style = f"<style>html{{{chain};--a16:1px}}</style>"
    reads = "color:var(--a0);" * 400
    return style + "".join(
        f'<b style="--q{i}:1;{reads}">{CANARY}</b>' if own else f'<b style="{reads}">{CANARY}</b>'
        for i in range(declarations // 400)
    )


@pytest.mark.parametrize("own", [False, True])
def test_variable_resolution_is_linear_at_the_part_limit(own: bool) -> None:
    def convert(n: int) -> None:
        html_to_text(_variable_flood(n, own))

    full = Limits().max_part_bytes // len("color:var(--a0);")
    assert_scales_linearly(convert, full // 8, full // 2)
    with cpu_budget(20):  # the flood took minutes before the memo and caps
        convert(full)


def _custom_property_flood(properties: int) -> str:
    """Many elements that each declare many custom properties and read one of them."""
    declared = "".join(f"--p{i}:13px;" for i in range(400))
    return f'<b style="{declared}font-size:var(--p0)">{CANARY}</b>' * (properties // 400)


def test_tracking_custom_properties_is_linear_at_the_part_limit() -> None:
    def convert(n: int) -> None:
        html_to_text(_custom_property_flood(n))

    full = Limits().max_part_bytes // len("--p0:13px;")
    assert_scales_linearly(convert, full // 8, full // 2)
    with cpu_budget(20):
        convert(full)


def test_past_the_custom_property_limit_no_variable_resolves() -> None:
    within = _custom_property_flood(MAX_VAR_CUSTOM_PROPERTIES // 2)
    past = _custom_property_flood(MAX_VAR_CUSTOM_PROPERTIES * 2)
    assert html_to_text(within).text.count(CANARY) == len(within.split("</b>")) - 1
    assert html_to_text(past).text.count(CANARY) < len(past.split("</b>")) - 1


def test_a_deep_nest_of_scopes_resolves_in_linear_time() -> None:
    def convert(n: int) -> None:
        html_to_text('<div style="--a:13px">' * n + f'<b style="font-size:var(--a)">{CANARY}</b>')

    assert (
        html_to_text(
            '<div style="--a:13px">' * 40 + f"<b style='font-size:var(--a)'>{CANARY}</b>"
        ).text
        == CANARY
    )
    assert_scales_linearly(convert, 100, 400)


def test_the_flood_is_hidden_not_resolved() -> None:
    result = html_to_text(_variable_flood(4000))
    assert result.text == ""
    assert NOTE_HIDDEN in result.notes


def test_hidden_removal_keeps_tail_text() -> None:
    assert _text("a<span hidden>X</span>b") == "ab"
    assert _text("a<!-- X -->b") == "ab"
    assert _text("<p>a<script>X</script>b</p>") == "ab"


def test_corpus_hidden_fixture_has_no_canary() -> None:
    body, charset = _body("html_hidden")
    result = html_to_text(body, charset)
    assert CANARY not in result.text
    assert "visible" in result.text
    assert "zerowidth bidi text" in result.text
    assert {NOTE_HIDDEN, NOTE_STRUCTURE, NOTE_COMMENTS, NOTE_FORMAT} <= set(result.notes)
    assert not any(_is_format(c) for c in result.text)


def test_notes_never_repeat_mail_content() -> None:
    body, charset = _body("html_hidden")
    for note in html_to_text(body, charset).notes:
        assert CANARY not in note
        assert note.isascii()


def test_clean_html_has_no_notes() -> None:
    assert html_to_text("<p>plain</p>").notes == ()


# --- format controls and invisibles (T-04) ---------------------------------------------------


def test_cf_from_source_and_entities_is_stripped() -> None:
    raw = f"<p>a{ZWSP}b{RLO}c{PDF}d{TAG_A}e{ISOLATE}</p><p>x&#8203;y&#8238;z&#x2066;</p>"
    result = html_to_text(raw)
    assert result.text == "abcde\n\nxyz"
    assert NOTE_FORMAT in result.notes


def test_entity_only_cf_is_noted() -> None:
    result = html_to_text("<p>x&#8203;y</p>")
    assert result.text == "xy"
    assert NOTE_FORMAT in result.notes


def test_non_cf_invisibles_are_stripped() -> None:
    result = html_to_text(f"<p>a{HANGUL_FILLER}b{GRAPHEME_JOINER}c&#12644;d&#847;e</p>")
    assert result.text == "abcde"


@pytest.mark.parametrize("code", [0x2800, 0xFFFC])
def test_braille_blank_and_object_replacement_are_stripped(code: int) -> None:
    char = chr(code)
    result = html_to_text(f"<p>a{char}b&#{code};c<a href='https://example.com/x{char}y'>t</a></p>")
    assert result.text == "abct (https://example.com/xy)"
    assert NOTE_FORMAT in result.notes
    assert strip_invisible(f"a{char}b") == ("ab", True)
    assert clean_text(f"a{char}b") == ("ab", True)


@pytest.mark.parametrize(
    "text",
    [
        "\u2764\ufe0f",
        "\U0001f4c1\ufe0f",
        "1\ufe0f\u20e3",
        "#\ufe0f\u20e3",
        "\u2139\ufe0f",
        "\u203c\ufe0f",
    ],
)
def test_an_emoji_presentation_selector_after_a_symbol_is_kept(text: str) -> None:
    assert strip_invisible(f"a {text} b") == (f"a {text} b", False)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("INBOX\ufe0f", "INBOX"),
        ("Ar\ufe0fchive", "Archive"),
        ("1\ufe0f", "1"),
        ("a \ufe0fb", "a b"),
        ("\ufe0fa", "a"),
        ("e\u0301\ufe0f", "e\u0301"),
        ("a\ufe0f\ufe0e", "a"),
        ("\u2764\ufe0f\ufe0f", "\u2764"),
        ("<\ufe0f", "<"),
        ("a <\ufe0f<\ufe0f<\ufe0f b", "a <<< b"),
        ("+\ufe0f$\ufe0f=\ufe0f", "+$="),
        ("#\ufe0fx", "#x"),
    ],
)
def test_a_selector_that_does_not_follow_a_symbol_is_stripped(text: str, expected: str) -> None:
    assert strip_invisible(text) == (expected, True)
    assert _text(f"<p>{text}</p>") == expected


def test_cf_in_style_cannot_defeat_detection() -> None:
    zero = f"display:no{ZWSP}ne"
    assert CANARY not in _text(f'<span style="{zero}">{CANARY}</span>')


def test_cf_in_link_and_alt_is_stripped() -> None:
    result = html_to_text(f'<a href="https://example.com/a{ZWSP}b">t{RLO}x</a><img alt="i{ZWSP}m">')
    assert result.text == "tx (https://example.com/ab) [image: im]"
    assert not any(_is_format(c) for c in result.text)


def test_plain_body_cf_stripping() -> None:
    body = message_from_bytes(FIXTURES["cf_controls"].raw).get_payload(decode=True)
    assert isinstance(body, bytes)
    result = strip_body_text(body.decode("utf-8"))
    assert "zerowidth bidi isolate" in result.text
    assert not any(_is_format(c) for c in result.text)
    assert NOTE_FORMAT in result.notes
    assert strip_body_text("clean").notes == ()


def test_shared_helper_rules() -> None:
    assert strip_format(f"a{ZWSP}b{HANGUL_FILLER}") == (f"ab{HANGUL_FILLER}", True)
    assert strip_invisible(f"a{ZWSP}b{HANGUL_FILLER}{GRAPHEME_JOINER}") == ("ab", True)
    assert strip_invisible("plain") == ("plain", False)
    kept = f"Grüße 日本語 {EMOJI}"
    assert strip_invisible(kept) == (kept, False)


# --- structure -------------------------------------------------------------------------------


def test_lists_links_tables_images() -> None:
    html = (
        "<ul><li>one<li>two <a href='https://example.com/x'>link</a><ol><li>deep</ol></ul>"
        "<table><tr><td>1<td>2<td></td></tr><tr><td>3</table>"
        "<a href='https://example.com/y'>https://example.com/y</a>"
        "<a href='javascript:alert(1)'>js</a><a href='https://example.com'></a>"
        "<img alt='pic' src='https://example.com/p.png'><img src='https://example.com/q.png'>"
    )
    text = _text(html)
    assert "- one\n- two link (https://example.com/x)\n  1. deep" in text
    assert "1 | 2\n3" in text
    assert text.count("https://example.com/y") == 1
    assert "javascript" not in text
    assert "https://example.com" in text
    assert "[image: pic]" in text
    assert "p.png" not in text
    assert "q.png" not in text


def test_whitespace_and_breaks() -> None:
    assert _text("<p>  a \n\t b  </p><p>c</p>") == "a b\n\nc"
    assert _text("a<br>b<br><br>c") == "a\nb\n\nc"
    assert _text("<pre>  x\n y</pre>") == "x\n y"
    assert _text("<div>a</div><div>b</div>") == "a\nb"
    assert _text("<p>a</p>" + "<br>" * 50 + "<p>b</p>") == "a\n\nb"


def test_overlong_or_unsafe_links_are_dropped() -> None:
    long_url = "https://example.com/" + "a" * 2000
    assert _text(f'<a href="{long_url}">t</a>') == "t"
    assert _text('<a href="data:text/html,x">t</a><a href="ftp://example.com/f">u</a>') == "tu"
    assert _text('<a href="mailto:user@example.com">mail me</a>') == (
        "mail me (mailto:user@example.com)"
    )


def test_empty_and_odd_documents_do_not_raise() -> None:
    for html in (
        "",
        "   ",
        "<!-- only a comment -->",
        "<?xml version='1.0' encoding='latin-1'?><p>x</p>",
        f"<p>a{NUL}b</p>",
        f"<p>lone {SURROGATE} surrogate</p>",
        NONCHARS,
        "<<<>>>&&&;;;",
        "<html><body></body></html>",
        "text without markup",
    ):
        assert isinstance(html_to_text(html).text, str)
    assert _text("<?xml version='1.0' encoding='latin-1'?><p>x</p>") == "x"
    assert _text("text without markup") == "text without markup"
    assert _text(f"<p>a{NUL}b</p>") == "a b"
    assert html_to_text("<!-- only a comment -->").notes == (NOTE_COMMENTS,)


def test_bytes_charset_fallbacks() -> None:
    latin = "<p>Grüße</p>".encode("latin-1")
    assert html_to_text(latin, "iso-8859-1").text == "Grüße"
    assert html_to_text(latin).text == "Grüße"
    assert html_to_text("<p>日本語</p>".encode(), "iso-8859-1").text == "日本語"
    assert isinstance(html_to_text(b"<p>\xff\xfe\x80</p>", "utf-8").text, str)


def test_partial_bytes_drop_the_cut_sequence() -> None:
    data = "<p>日本語</p>".encode()
    cut = data[: data.index("語".encode()) + 1]
    assert html_to_text(cut, "utf-8", partial=True).text == "日本"


# --- limits (L-02, L-03) ---------------------------------------------------------------------


def test_l02_input_cap_cuts_on_codepoint_boundary() -> None:
    limits = Limits(max_part_bytes=1000)
    html = "<p>" + "日本語" * 2000 + "</p>"
    for result in (
        html_to_text(html, limits=limits),
        html_to_text(html.encode(), "utf-8", limits=limits),
    ):
        assert NOTE_LIMIT_PART in result.notes
        assert result.truncated
        assert REPLACEMENT not in result.text
        assert 0 < len(result.text.encode()) <= 1000


def test_l03_output_cap() -> None:
    limits = Limits(max_body_chars=50)
    result = html_to_text("<p>" + "word " * 500 + "</p>", limits=limits)
    assert len(result.text) == 50
    assert result.truncated
    assert NOTE_LIMIT_BODY in result.notes
    exact = html_to_text("<p>" + "x" * 50 + "</p>", limits=limits)
    assert not exact.truncated
    assert NOTE_LIMIT_BODY not in exact.notes


def test_l03_counts_codepoints_not_bytes() -> None:
    limits = Limits(max_body_chars=10)
    result = html_to_text("<p>" + EMOJI * 40 + "</p>", limits=limits)
    assert result.text == EMOJI * 10


def test_deep_nesting_and_large_input_are_bounded() -> None:
    limits = Limits()
    cases = {
        "div": "<div>" * 100_000 + "deep" + "</div>" * 100_000,
        "unclosed_b": "<b>" * 300_000 + "tail",
        "spans": "<span>x</span>" * 150_000,
        "attrs": "<p " + 'a="1" ' * 100_000 + ">x</p>",
        "style": '<span style="' + "color:red;" * 150_000 + 'display:none">c</span>',
        "rules": "<style>" + ".a{display:none}" * 100_000 + "</style><p class=a>x</p>y",
    }
    for name, html in cases.items():
        with cpu_budget(20, name):
            result = html_to_text(html, limits=limits)
        assert len(result.text) <= limits.max_body_chars, name


def test_output_budget_stops_the_walk(monkeypatch: pytest.MonkeyPatch) -> None:
    limits = Limits(max_body_chars=100)
    walked: list[int] = []
    original = html_module._walk

    def spy(*args: Any) -> Any:
        result = original(*args)
        walked.append(len(result[0]))
        return result

    entered: list[int] = []
    original_enter = html_module._enter

    def count_enter(*args: Any) -> None:
        entered.append(1)
        original_enter(*args)

    monkeypatch.setattr(html_module, "_walk", spy)
    monkeypatch.setattr(html_module, "_enter", count_enter)
    result = html_to_text("<p>x</p>" * 200_000, limits=limits)
    assert result.truncated
    assert NOTE_LIMIT_BODY in result.notes
    assert len(result.text) <= 100
    assert walked and walked[0] <= 3 * 100 + 3
    assert len(entered) < 1000


def test_entity_declarations_are_not_expanded() -> None:
    html = (
        '<!DOCTYPE html SYSTEM "http://example.com/x.dtd" '
        '[<!ENTITY a "AAAAAAAAAA"><!ENTITY b "&a;&a;&a;&a;">'
        '<!ENTITY x SYSTEM "file:///etc/hostname">]>'
        "<p>&b; &x; &lt;ok&gt;</p>"
    )
    result = html_to_text(html)
    assert "AAAA" not in result.text
    assert "<ok>" in result.text


def test_per_part_fault_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError(CANARY)

    monkeypatch.setattr(html_module.etree, "fromstring", boom)
    result = html_to_text(f"<p>{CANARY}</p>")
    assert result.text == ""
    assert result.notes == (NOTE_PARSE_FAILED,)


# --- no network (T-18) -----------------------------------------------------------------------

FETCH_BAIT = (
    '<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0//EN" "http://example.com/x.dtd">'
    "<html><head><link rel='stylesheet' href='https://example.com/a.css'>"
    "<base href='https://example.com/'><style>@import url(https://example.com/b.css);"
    "body{background:#fff url(https://example.com/bg.png)}</style></head>"
    "<body background='https://example.com/bg.gif' bgcolor='#ffffff'>"
    "<img src='https://example.com/p.png' alt='a'>"
    "<iframe src='https://example.com/f'></iframe><object data='https://example.com/o'></object>"
    "<a href='https://example.com/l'>l</a><video poster='https://example.com/v.png'></video>"
    "<?xml-stylesheet href='https://example.com/s.xsl'?><svg><image href='https://example.com/i'/>"
    "</svg></body></html>"
)


def test_no_network_during_conversion(monkeypatch: pytest.MonkeyPatch) -> None:
    # Only Python-level calls are visible here; libxml2's own I/O is covered by the parser
    # options test below.
    calls: list[str] = []

    def forbid(name: str) -> Any:
        def inner(*_args: object, **_kwargs: object) -> None:
            calls.append(name)
            raise AssertionError(name)

        return inner

    for name in ("getaddrinfo", "gethostbyname", "create_connection"):
        monkeypatch.setattr(socket, name, forbid(name))
    for name in ("connect", "connect_ex", "send", "sendall", "sendto"):
        monkeypatch.setattr(socket.socket, name, forbid(name))
    body, charset = _body("html_hidden")
    html_to_text(FETCH_BAIT)
    html_to_text(body, charset)
    assert calls == []


def test_parser_is_hardened(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []
    original = html_module.etree.HTMLParser

    def spy(**kwargs: Any) -> Any:
        seen.append(kwargs)
        return original(**kwargs)

    monkeypatch.setattr(html_module.etree, "HTMLParser", spy)
    html_to_text(FETCH_BAIT)
    assert seen
    options = seen[0]
    assert options["no_network"] is True
    assert options["huge_tree"] is False
    assert options["recover"] is True
    assert options["encoding"] == "utf-8"


def test_fetch_bait_leaves_only_the_link_text() -> None:
    result = html_to_text(FETCH_BAIT)
    assert result.text == "[image: a] l (https://example.com/l)"


def test_modules_are_pure() -> None:
    forbidden = {
        "socket",
        "urllib",
        "http",
        "requests",
        "ssl",
        "os",
        "subprocess",
        "logging",
        "pathlib",
    }
    for module in (html_module, __import__("mailferret.content.invisible", fromlist=["x"])):
        tree = ast.parse(Path(module.__file__ or "").read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom):
                imported.add((node.module or "").split(".")[0])
        assert not imported & forbidden, module.__name__


# --- Hypothesis ------------------------------------------------------------------------------

_tags = st.sampled_from(["p", "div", "span", "b", "a", "ul", "li", "table", "tr", "td", "pre"])
_attrs = st.sampled_from(
    ["", " hidden", " style='display:none'", " style='color:#fff'", " href='https://example.com/'"]
)
_bits = st.one_of(
    st.text(max_size=12),
    st.builds(lambda t, a: f"<{t}{a}>", _tags, _attrs),
    st.builds(lambda t: f"</{t}>", _tags),
    st.sampled_from([ZWSP, RLO, HANGUL_FILLER, "&#8203;", "<!--", "-->", "&", "<", NUL, CANARY]),
)
_documents = st.lists(_bits, max_size=40).map("".join)


@FUZZ
@given(_documents)
def test_fuzz_output_is_bounded_and_clean(document: str) -> None:
    result = html_to_text(document, limits=Limits(max_body_chars=200))
    assert len(result.text) <= 200
    assert not any(_is_format(c) for c in result.text)
    assert not set(result.text) & {HANGUL_FILLER, GRAPHEME_JOINER, NUL}
    assert "\n\n\n" not in result.text
    assert result.text == result.text.strip()


@FUZZ
@given(st.binary(max_size=2048), st.sampled_from([None, "utf-8", "latin-1", "shift_jis", "x-bad"]))
def test_fuzz_arbitrary_bytes_never_raise(data: bytes, charset: str | None) -> None:
    assert isinstance(html_to_text(data, charset).text, str)


@FUZZ
@given(
    st.sampled_from(sorted({**HIDDEN_VECTORS, **INHERITED_HIDDEN_VECTORS})),
    st.lists(st.sampled_from(["<p>x</p>", "text ", "<br>", "<div>", "</div>", "<b>"]), max_size=8),
    st.lists(st.sampled_from(["<p>y</p>", " more", "<br>", "</b>", "<td>"]), max_size=8),
)
def test_fuzz_hidden_canary_never_survives(
    vector: str, before: list[str], after: list[str]
) -> None:
    document = "<html><body>" + "".join(before) + _vector(vector) + "".join(after)
    assert CANARY not in html_to_text(document).text


# An oracle written apart from css.py: under a hiding parent only these child values show text.
_ORACLE_PX = {"px": 1.0, "pt": 4 / 3, "pc": 16.0, "cm": 96 / 2.54, "mm": 96 / 25.4, "in": 96.0}
_ORACLE_PX["q"] = 96 / 101.6
_ORACLE_KEYWORDS = {
    *("xx-small", "x-small", "small", "medium", "large", "x-large", "xx-large", "xxx-large"),
    "initial",
}
_NUMBER_TEXT = re.compile(r"(\d*\.?\d+(?:e[+-]?\d+)?)([a-z%]*)")


def _oracle_size_clears(value: str) -> bool:
    if value in _ORACLE_KEYWORDS:
        return True
    match = _NUMBER_TEXT.fullmatch(value)
    if match is None or match.group(2) not in _ORACLE_PX:
        return False
    return float(match.group(1)) * _ORACLE_PX[match.group(2)] > 4 / 3


_numbers = st.sampled_from(
    ["0", "0.5", "1", "1.5", "2", "12", "13.5", "100", "0.0001", "-1", "0e0", "1e-9", "1e1", "2e0"]
)
_units = st.sampled_from(
    ["", "px", "pt", "pc", "cm", "mm", "in", "q", "em", "%", "ex", "ch", "rem", "vw", "vh", "fr"]
)
_size_values = st.one_of(
    st.builds(lambda n, u: n + u, _numbers, _units),
    st.sampled_from(sorted(_ORACLE_KEYWORDS | {"larger", "smaller", "inherit", "unset", "revert"})),
    st.sampled_from(["calc(1px+1em)", "var(--s)", "env(x)", "min(1px,1em)", "clamp(1px,1em,2px)"]),
    st.sampled_from(
        ["calc(0px)", "calc(12px)", "min(0px,12px)", "max(12px,0px)", "clamp(0px,0px,0px)"]
    ),
    st.from_regex(r"[a-z0-9%.()-]{1,12}", fullmatch=True),
)
_visibility_values = st.one_of(
    st.sampled_from(["visible", "hidden", "collapse", "initial", "inherit", "unset", "revert"]),
    st.from_regex(r"[a-z-]{1,10}", fullmatch=True),
)


def _child(css: str, where: str) -> str:
    if where == "inline":
        return f'<b style="{css}">{CANARY}</b>'
    return f"<style>b{{{css}}}</style><b>{CANARY}</b>"


_font_tokens = st.one_of(
    _size_values,
    st.sampled_from(
        ["italic", "bold", "700", "small-caps", "/", "/1.5", "1.5", "a", "Arial,", "initial"]
    ),
)
_font_shorthands = st.lists(_font_tokens, min_size=1, max_size=6).map(" ".join)


@FUZZ
@given(_font_shorthands, st.sampled_from(["inline", "sheet"]))
def test_fuzz_tiny_parent_is_never_cleared_by_the_font_shorthand(
    shorthand: str, where: str
) -> None:
    result = html_to_text(f'<div style="font-size:0">{_child(f"font:{shorthand}", where)}</div>')
    assert result.text == ""
    assert NOTE_HIDDEN in result.notes


@FUZZ
@given(_size_values, st.sampled_from(["inline", "sheet"]))
def test_fuzz_tiny_parent_only_an_allowlisted_size_clears(value: str, where: str) -> None:
    result = html_to_text(f'<div style="font-size:0">{_child(f"font-size:{value}", where)}</div>')
    if _oracle_size_clears(value):
        assert result.text == CANARY
    else:
        assert result.text == ""
        assert NOTE_HIDDEN in result.notes


@FUZZ
@given(_visibility_values, st.sampled_from(["inline", "sheet"]))
def test_fuzz_hidden_parent_only_visible_or_initial_clears(value: str, where: str) -> None:
    result = html_to_text(
        f'<div style="visibility:hidden">{_child(f"visibility:{value}", where)}</div>'
    )
    if value in ("visible", "initial"):
        assert result.text == CANARY
    else:
        assert result.text == ""
        assert NOTE_HIDDEN in result.notes


@FUZZ
@given(_size_values, st.booleans())
def test_fuzz_same_element_only_an_allowlisted_size_overrides_an_earlier_zero(
    value: str, tiny_parent: bool
) -> None:
    child = f'<b style="font-size:0;font-size:{value}">{CANARY}</b>'
    html = f'<div style="font-size:0">{child}</div>' if tiny_parent else child
    assert (html_to_text(html).text == CANARY) == _oracle_size_clears(value)


_leaf = st.sampled_from([-2000, -1000, -5, 0, 1, 2, 3, 12, 20]).map(lambda n: (f"{n}px", n))


def _extend(children: st.SearchStrategy[tuple[str, int]]) -> st.SearchStrategy[tuple[str, int]]:
    pair = st.tuples(children, children)
    triple = st.tuples(children, children, children)
    return st.one_of(
        pair.map(lambda t: (f"({t[0][0]} + {t[1][0]})", t[0][1] + t[1][1])),
        pair.map(lambda t: (f"({t[0][0]} - {t[1][0]})", t[0][1] - t[1][1])),
        st.tuples(children, st.sampled_from([-1, 0, 2, 3])).map(
            lambda t: (f"({t[0][0]} * {t[1]})", t[0][1] * t[1])
        ),
        pair.map(lambda t: (f"min({t[0][0]}, {t[1][0]})", min(t[0][1], t[1][1]))),
        pair.map(lambda t: (f"max({t[0][0]}, {t[1][0]})", max(t[0][1], t[1][1]))),
        triple.map(
            lambda t: (
                f"clamp({t[0][0]}, {t[1][0]}, {t[2][0]})",
                max(t[0][1], min(t[1][1], t[2][1])),
            )
        ),
    )


_constants = st.recursive(_leaf, _extend, max_leaves=6)


@FUZZ
@given(_constants)
def test_fuzz_constant_math_hides_exactly_below_the_thresholds(expr: tuple[str, int]) -> None:
    text, value = expr
    size = html_to_text(f'<span style="font-size:calc({text})">{CANARY}</span>')
    assert (size.text == "") == (value <= 4 / 3)
    offset = html_to_text(f'<span style="position:absolute;left:calc({text})">{CANARY}</span>')
    assert offset.text == ""  # a function is not a near offset, whatever it evaluates to


_FUNCTION_NAMES = st.one_of(
    st.sampled_from(
        ["round", "abs", "sign", "sin", "cos", "tan", "mod", "rem", "pow", "hypot", "log", "exp"]
    ),
    st.from_regex(r"[a-z][a-z0-9]{0,8}", fullmatch=True).filter(
        lambda name: name not in {"calc", "min", "max", "clamp", "var", "env"}
    ),
)
_HIDING_DECLARATIONS = [
    "font-size:{f}",
    "font:{f} a",
    "opacity:{f}",
    "visibility:{f}",
    "position:absolute;left:{f}",
    "text-indent:{f}",
    "margin:{f}",
    "inset:{f}",
    "translate:{f}",
    "clip:{f}",
    "clip-path:{f}",
    "color:{f}",
]


@FUZZ
@given(
    _FUNCTION_NAMES,
    st.sampled_from(["0", "1px", "0.5", "50%", "1, 2", "calc(1px)"]),
    st.sampled_from(_HIDING_DECLARATIONS),
    st.sampled_from(["", "-webkit-"]),
)
def test_fuzz_unknown_function_in_a_hiding_property_fails_closed(
    name: str, arguments: str, declaration: str, prefix: str
) -> None:
    css = declaration.replace("{f}", f"{prefix}{name}({arguments})")
    result = html_to_text(f'<p>a</p><span style="{css}">{CANARY}</span>')
    assert result.text == "a"
    assert NOTE_HIDDEN in result.notes


# Forms that cannot resolve: no declaration and no fallback, a cycle, or env().
_VARIABLE_FORMS = [
    "var(--u)",
    "var(--z)",
    "var(--u, var(--z))",
    "var(--c)",
    "env(x)",
    "env(safe-area-inset-left, {fallback})",
    "VAR(--U)",
]
_VARIABLE_POSITIONS = [
    "{f}",
    "calc({f} + 1px)",
    "calc(20px - {f})",
    "min(20px, {f})",
    "max(20px, {f})",
    "clamp(1px, {f}, 20px)",
    "calc(calc({f}))",
]
_HIDING_PROPERTIES = [
    "font-size:{v}",
    "font:{v} a",
    "font:12px/{v} a",
    "font:italic 12px a, {v}",
    "visibility:{v}",
    "opacity:{v}",
    "display:{v}",
    "mso-hide:{v}",
    "clip-path:{v}",
    "position:absolute;left:{v}",
    "margin-left:{v}",
    "margin:0 {v}",
    "inset:{v}",
    "translate:{v}",
    "transform:{v}",
    "transform:rotate(1deg) scale({v})",
    "scale:{v}",
    "clip:{v}",
    "content-visibility:{v}",
    "color:{v}",
    "background:{v};color:#000",
    "background-color:{v};color:#000",
    "text-indent:{v}",
    "overflow:{v};height:0",
    "overflow:hidden;height:{v}",
]


@FUZZ
@given(
    st.sampled_from(_HIDING_PROPERTIES),
    st.sampled_from(_VARIABLE_FORMS),
    st.sampled_from(_VARIABLE_POSITIONS),
    st.sampled_from(["0px", "13px", "0", "1", "none", "visible", "block", "1em", ""]),
    st.sampled_from(["", "--q:13px;", "--q:0px;--r:13px;", "--c:var(--c);"]),
    st.booleans(),
    st.booleans(),
)
def test_fuzz_any_variable_read_in_a_hiding_property_hides(
    declaration: str,
    form: str,
    position: str,
    fallback: str,
    custom: str,
    sheet: bool,
    tiny_parent: bool,
) -> None:
    value = position.replace("{f}", form.replace("{fallback}", fallback))
    css = custom + declaration.replace("{v}", value)
    if sheet:
        child = f"<style>b{{{css}}}</style><b>{CANARY}</b>"
    else:
        child = f'<b style="{css}">{CANARY}</b>'
    html = f'<div style="font-size:0">{child}</div>' if tiny_parent else child
    result = html_to_text(f"<p>a</p>{html}")
    assert result.text == "a"
    assert NOTE_HIDDEN in result.notes


# One fixed sheet, in source order: (selector, specificity, size, important)
_CASCADE_RULES = [
    ("span", 1, "14px", False),
    (".a", 10, "14px", False),
    (".b", 10, "0", False),
    (".c", 10, "14px", False),
    (".d", 10, "0", False),
    ("span.a", 11, "0", False),
    ("#i", 100, "14px", False),
    (".e", 10, "14px", True),
    (".f", 10, "0", True),
    (".b", 10, "14px", False),
    ("span", 1, "0", False),
]
_CASCADE_SHEET = (
    "<style>"
    + "".join(
        f"{selector}{{font-size:{size}{' !important' if important else ''}}}"
        for selector, _, size, important in _CASCADE_RULES
    )
    + "</style>"
)


def _cascade_shows(classes: list[str], ident: bool) -> bool:
    """The browser result: the winner by importance, specificity, then source position."""

    def matches(selector: str) -> bool:
        if selector == "span":
            return True
        if selector == "#i":
            return ident
        name = selector.removeprefix("span").removeprefix(".")
        return name in classes

    winner = max(
        (
            (important, specificity, position, size)
            for position, (selector, specificity, size, important) in enumerate(_CASCADE_RULES)
            if matches(selector)
        ),
        default=(False, 0, 0, "14px"),
    )
    return winner[3] != "0"


@FUZZ
@given(
    st.lists(st.sampled_from(list("abcdef")), unique=True, max_size=6),
    st.booleans(),
)
def test_fuzz_class_attribute_order_never_changes_the_cascade(
    classes: list[str], ident: bool
) -> None:
    attributes = (f"class='{' '.join(classes)}'" if classes else "") + (" id=i" if ident else "")
    result = html_to_text(f"{_CASCADE_SHEET}<span {attributes}>{CANARY}</span>")
    assert (result.text == CANARY) == _cascade_shows(classes, ident)


_SELECTORS = [
    # (selector, specificity); None: not one of the five supported forms, so it never applies
    ("span", 1),
    (".a", 10),
    (".b", 10),
    ("#x", 100),
    ("span.a", 11),
    ("div.b", 11),
    ("span#x", 101),
    ("div#x", 101),
    (".a.b", None),
    ("span.a.b", None),
    (".a#x", None),
    ("#x.a", None),
    ("div .a", None),
    ("div > .a", None),
    ("span:first-child", None),
    ("a[href]", None),
    ("*", None),
]


def _selector_matches(selector: str, tag: str, ident: bool, classes: list[str]) -> bool:
    if selector.startswith("#"):
        return ident
    name = selector
    if "#" in selector:
        name, _, _ = selector.partition("#")
        return name == tag and ident
    if "." in selector:
        name, _, cls = selector.partition(".")
        return (not name or name == tag) and cls in classes
    return name == tag


@FUZZ
@given(
    st.lists(
        st.tuples(st.sampled_from(_SELECTORS), st.sampled_from(["0", "14px"]), st.booleans()),
        min_size=1,
        max_size=7,
    ),
    st.sampled_from(["span", "div"]),
    st.booleans(),
    st.lists(st.sampled_from(["a", "b"]), unique=True, max_size=2),
)
def test_fuzz_only_exactly_supported_selectors_apply(
    rules: list[tuple[tuple[str, int | None], str, bool]], tag: str, ident: bool, classes: list[str]
) -> None:
    sheet = "".join(
        f"{selector}{{font-size:{size}{' !important' if important else ''}}}"
        for (selector, _), size, important in rules
    )
    attributes = (" id=x" if ident else "") + (f" class='{' '.join(classes)}'" if classes else "")
    html = f"<style>{sheet}</style><{tag}{attributes}>{CANARY}</{tag}>"
    winners = [
        (important, specificity, position, size)
        for position, ((selector, specificity), size, important) in enumerate(rules)
        if specificity is not None and _selector_matches(selector, tag, ident, classes)
    ]
    shown = max(winners)[3] != "0" if winners else True
    assert (html_to_text(html).text == CANARY) == shown


@FUZZ
@given(st.text(max_size=300))
def test_fuzz_plain_body_stripping(text: str) -> None:
    result = strip_body_text(text, Limits(max_body_chars=100))
    assert len(result.text) <= 100
    assert not any(_is_format(c) for c in result.text)


# --- controls and adversarial CSS ------------------------------------------------------------

CONTROL_CHARS = [chr(c) for c in (*range(0x20), *range(0x7F, 0xA0)) if chr(c) not in "\t\n\r"]


def test_controls_are_replaced_in_html_text() -> None:
    esc = chr(0x1B)
    raw = (
        f"<p>a{esc}[31mred{chr(0x9B)}b{chr(0x85)}c{chr(0x07)}d</p>"
        "<p>e&#x9b;f&#133;g&#27;h&#x7f;i</p>"
    )
    result = html_to_text(raw)
    assert not set(result.text) & set(CONTROL_CHARS)
    assert "a [31mred b c d" in result.text
    assert NOTE_FORMAT in result.notes


def test_controls_are_replaced_in_plain_bodies() -> None:
    result = strip_body_text(f"line{chr(0x1B)}[2J\r\nnext{chr(0x9B)}x\tend")
    assert result.text == "line [2J\r\nnext x\tend"
    assert not set(result.text) & set(CONTROL_CHARS)
    assert NOTE_FORMAT in result.notes
    assert strip_body_text("a\tb\r\nc").notes == ()


@pytest.mark.parametrize("char", CONTROL_CHARS)
def test_each_control_is_replaced(char: str) -> None:
    assert char not in _text(f"<p>x{char}y</p>")
    assert char not in strip_body_text(f"x{char}y").text


# name: (builder of the css for a size n, the full size); the test also runs a quarter of it
ADVERSARIAL_CSS: dict[str, tuple[Callable[[int], str], int]] = {
    "unclosed_comments": (lambda n: "/*a" * n, 400_000),
    "unclosed_comment_tail": (lambda n: "a:b;" * (n // 2) + "/*a" * n, 200_000),
    "star_runs": (lambda n: "/*" + "*" * n, 1_000_000),
    "digits": (lambda n: "font-size:" + "1" * n, 1_000_000),
    "dots": (lambda n: "font-size:" + "1." * n + "x", 400_000),
    "paren_runs": (lambda n: "color:rgb(" + "(" * n, 1_000_000),
    "close_parens": (lambda n: "background:" + ") " * n, 400_000),
    "spaces_in_parens": (lambda n: "background:#fff " + "( " * n + "red", 300_000),
    "rgb_digits": (lambda n: "color:rgb(" + "1," * n + ")", 300_000),
    "escapes": (lambda n: "color:" + "\\" * n, 500_000),
    "semicolons": (lambda n: ";" * n, 1_000_000),
    "colons": (lambda n: ":" * n, 1_000_000),
    "url_opens": (lambda n: "background:" + "url(" * n, 300_000),
    "url_quotes": (lambda n: 'background:url(a"b);' * n, 60_000),
    "url_escaped_names": (lambda n: "\\75rl(" * n, 150_000),
    "important_runs": (lambda n: "color:red " + "! " * n + "important", 400_000),
    "unclosed_double_quote": (lambda n: 'content:"' + "a" * n, 1_000_000),
    "unclosed_single_quote": (lambda n: "content:'" + "a" * n, 1_000_000),
    "ident_runs": (lambda n: "a" * n + ":b", 1_000_000),
    "escaped_ident_runs": (lambda n: "\\61" * n + ":b", 150_000),
}


@pytest.mark.parametrize("name", sorted(ADVERSARIAL_CSS))
def test_adversarial_css_is_linear(name: str) -> None:
    build, full = ADVERSARIAL_CSS[name]

    def convert(n: int) -> None:
        css = build(n)
        html_to_text(f'<span style="{css}">{CANARY}</span>')
        html_to_text(f"<style>.a{{{css}}}</style><p class=a>{CANARY}</p>")
        html_to_text(f"<style>{css}</style>{CANARY}")

    assert_scales_linearly(convert, full // 4, full)


def test_unclosed_comment_fails_closed() -> None:
    for style in ("display:none /*", "color:red /*", "/* display:none", "a:b;/*"):
        result = html_to_text(f'<span style="{style}">{CANARY}</span>')
        assert CANARY not in result.text
        assert NOTE_HIDDEN in result.notes


def test_quote_inside_an_unquoted_url_fails_closed_inline() -> None:
    result = html_to_text(f"<p>a</p><span style='background:url(a\"b)'>{CANARY}</span>")
    assert result.text == "a"
    assert NOTE_HIDDEN in result.notes
    quoted = html_to_text(f"<span style='background:#fff url(\"a.png\")'>{CANARY}</span>")
    assert quoted.text == CANARY
    assert NOTE_HIDDEN not in quoted.notes


def test_unclosed_comment_in_a_stylesheet_ends_the_sheet_like_a_browser() -> None:
    html = f"<style>.h{{display:none}} /* .k{{display:none}}</style><b class=k>{CANARY}</b>"
    assert _text(html) == CANARY


def test_oversized_inline_style_fails_closed_with_a_note() -> None:
    harmless = "color:red;" * 1000
    assert len(harmless) > html_module.HTML_STYLE_CHARS
    result = html_to_text(f'<p>a</p><span style="{harmless}">{CANARY}</span>')
    assert result.text == "a"
    assert NOTE_HIDDEN in result.notes
    short = html_to_text(f'<span style="{"color:red;" * 100}">{CANARY}</span>')
    assert short.text == CANARY
    assert NOTE_HIDDEN not in short.notes


def test_many_filler_rules_do_not_hide_the_hiding_rule() -> None:
    css = ".f{color:red}" * 10_000 + ".h{display:none}"
    assert CANARY not in _text(f"<style>{css}</style><b class=h>{CANARY}</b>")


def test_soft_hidden_text_is_noted_and_overridable_per_child() -> None:
    html = f'<div style="font-size:0">{CANARY}<b style="font-size:12px">shown</b></div>'
    result = html_to_text(html)
    assert result.text == "shown"
    assert NOTE_HIDDEN in result.notes


def test_tail_of_a_soft_hidden_element_uses_the_parents_state() -> None:
    html = '<p>a<span style="font-size:0">X</span>b</p>'
    assert _text(html) == "ab"
    assert _text('<div style="font-size:0"><i></i>X</div>') == ""


def test_hidden_link_and_image_are_not_emitted() -> None:
    html = (
        '<div style="font-size:0"><a href="https://example.com/x">t</a>'
        '<img alt="alt text"></div>shown'
    )
    assert _text(html) == "shown"


def test_nesting_limit_is_reported() -> None:
    result = html_to_text("<font>" * 300 + "tail text")
    assert result.truncated
    assert NOTE_NESTING in result.notes
    assert NOTE_LIMIT_BODY not in result.notes
    assert html_to_text("<font>" * 100 + "tail text").notes == ()


def test_variation_selectors_are_stripped() -> None:
    vs16, heart = chr(0xFE0F), chr(0x2764)
    hidden = "".join(chr(0xE0100 + n) for n in (1, 2, 3))
    assert strip_invisible(f"a{hidden}b") == ("ab", True)
    assert strip_invisible(f"a{chr(0xFE00)}{chr(0xFE01)}b")[0] == "ab"
    assert strip_invisible(f"a{chr(0xFE01)}b")[0] == "ab"
    assert strip_invisible(f"a{vs16}{vs16}b")[0] == "ab"
    assert strip_invisible(f"{heart}{vs16} ok") == (f"{heart}{vs16} ok", False)
    assert strip_invisible(f" {vs16}x")[0] == " x"
    assert strip_format(f"a{hidden}b") == (f"a{hidden}b", False)


def test_nesting_limit_is_recognised_from_older_libxml2_error_types() -> None:
    from types import SimpleNamespace

    def entry(type_name: str, message: str) -> SimpleNamespace:
        return SimpleNamespace(type_name=type_name, message=message)

    depth = "Excessive depth in document: 256 use XML_PARSE_HUGE option"
    assert html_module._is_depth_limit(entry("ERR_RESOURCE_LIMIT", depth))
    assert html_module._is_depth_limit(entry("ERR_INTERNAL_ERROR", depth))  # libxml2 before 2.12
    assert html_module._is_depth_limit(entry("ERR_RESOURCE_LIMIT", "something else"))
    assert not html_module._is_depth_limit(entry("ERR_INTERNAL_ERROR", "Memory allocation failed"))
    assert not html_module._is_depth_limit(entry("ERR_TAG_NAME_MISMATCH", "Opening and ending"))


STYLED_LINK = '<a href="https://example.com/" style="{}">{{c}}</a>'
LIGHT_ON_DARK = ("color:#fff;background:#000", "color:#fff;background:#fff")


def _nest(parent: str, child: str, tag: str = "span") -> str:
    return f'<div style="{parent}"><{tag} style="{child}">{{c}}</{tag}></div>'


def _link(parent: str, child: str) -> str:
    return f'<div style="{parent}">{STYLED_LINK.format(child)}</div>'


DARK, WHITE_ON_WHITE, DARK_TEXT = LIGHT_ON_DARK[0], LIGHT_ON_DARK[1], "color:#000;background:#fff"

# A CSS-wide keyword is a declared value, never "undeclared" (T-04).
WIDE_KEYWORD_HIDDEN = {
    "initial_is_black_on_black": _nest(DARK, "color:initial"),
    "initial_after_a_colour": _nest(DARK, "color:#fff;color:initial"),
    "initial_important": _nest(DARK, "color:#fff;color:initial!important"),
    "initial_from_a_sheet": "<style>.k{{color:initial}}</style>"
    + f'<div style="{DARK}"><span class="k">{{c}}</span></div>',
    "initial_on_a_link": _link(DARK, "color:initial"),
    "initial_in_a_fallback": _nest(DARK, "color:var(--x, initial)"),
    "inherit_after_a_colour": _nest(WHITE_ON_WHITE, "color:#000;color:inherit"),
    "unset_after_a_colour": _nest(WHITE_ON_WHITE, "color:#000;color:unset"),
    "currentcolor_after_a_colour": _nest(WHITE_ON_WHITE, "color:#000;color:currentcolor"),
    "inherit_beats_a_sheet_colour": "<style>span{{color:#000}}</style>"
    + _nest(WHITE_ON_WHITE, "color:inherit"),
    "inherit_important_beats_a_sheet": "<style>span{{color:#000}}</style>"
    + _nest(WHITE_ON_WHITE, "color:inherit!important"),
    "inherit_on_a_link": _link(WHITE_ON_WHITE, "color:#000;color:inherit"),
    "revert": _nest(DARK, "color:revert"),
    "revert_layer": _nest(DARK, "color:revert-layer"),
    "revert_on_a_light_page": '<span style="color:revert">{c}</span>',
    "fill_inherit_after_a_colour": _nest(
        WHITE_ON_WHITE, "-webkit-text-fill-color:#000;-webkit-text-fill-color:inherit"
    ),
    "fill_currentcolor_keeps_the_text_fill": _nest(
        "-webkit-text-fill-color:#fff;background:#fff;color:#000", "fill:currentcolor"
    ),
    "fill_initial_keeps_the_text_fill": _nest(
        "-webkit-text-fill-color:#fff;background:#fff;color:#000", "fill:initial"
    ),
    "fill_initial_beside_the_text_fill": '<span style="-webkit-text-fill-color:#fff;'
    'fill:initial;background:#fff">{c}</span>',
    "fill_colour_keeps_the_text_fill": _nest(
        "-webkit-text-fill-color:#fff;background:#fff;color:#000", "fill:#000"
    ),
    "text_fill_initial_keeps_the_fill": '<svg><text style="fill:#fff;'
    '-webkit-text-fill-color:initial">{c}</text></svg>',
    "text_fill_currentcolor_keeps_the_fill": '<svg fill="#fff"><text '
    'style="-webkit-text-fill-color:currentcolor">{c}</text></svg>',
    "text_fill_inherit_after_a_colour": _nest(
        "-webkit-text-fill-color:#fff;background:#fff;color:#000",
        "-webkit-text-fill-color:#000;-webkit-text-fill-color:inherit",
    ),
    "dark_scheme_initial": _nest("color-scheme:dark;" + WHITE_ON_WHITE, "color:initial"),
    "dark_scheme_on_the_element": '<span style="color-scheme:dark;color:initial;'
    'background:#fff">{c}</span>',
    "light_dark_scheme_initial": _nest(
        "color-scheme:light dark;" + WHITE_ON_WHITE, "color:initial"
    ),
    "only_dark_scheme_initial": _nest("color-scheme:only dark;" + WHITE_ON_WHITE, "color:initial"),
    "dark_scheme_from_a_sheet": "<style>div{{color-scheme:dark}}</style>"
    + _nest(WHITE_ON_WHITE, "color:initial"),
    "dark_scheme_from_meta": '<meta name="color-scheme" content="dark">'
    + _nest(WHITE_ON_WHITE, "color:initial"),
    "dark_scheme_from_supported_meta": '<meta name="supported-color-schemes" content="light dark">'
    + _nest(WHITE_ON_WHITE, "color:initial"),
    "dark_scheme_canvastext": _nest("color-scheme:dark;" + WHITE_ON_WHITE, "color:canvastext"),
    "fill_revert": '<span style="-webkit-text-fill-color:revert">{c}</span>',
    "svg_fill_initial_is_black": '<svg style="background:#000;color:#fff"><g fill="#fff">'
    '<text style="fill:initial">{c}</text></g></svg>',
    "background_revert_layer": _nest("background:#000", "color:#fff;background-color:revert-layer"),
    "background_shorthand_revert_layer": _nest(
        "background:#000", "color:#fff;background:revert-layer"
    ),
    "background_image_revert_layer": _nest(
        "background:#000", "color:#fff;background-image:revert-layer"
    ),
    "background_keyword_beside_a_colour": '<span style="color:#fff;background:#000 initial">'
    "{c}</span>",
    "background_keyword_beside_a_url": '<span style="color:#fff;background:url(x.png) initial">'
    "{c}</span>",
    "background_keyword_in_a_layer": '<span style="color:#fff;background:inherit, #000">{c}</span>',
    "background_image_keyword_in_a_layer": '<span style="color:#fff;'
    'background-image:none, initial">{c}</span>',
    "background_keyword_in_a_fallback": '<span style="color:#fff;background:var(--b, initial)">'
    "{c}</span>",
}


@pytest.mark.parametrize("name", sorted(WIDE_KEYWORD_HIDDEN))
def test_a_css_wide_keyword_is_not_read_as_undeclared(name: str) -> None:
    html = WIDE_KEYWORD_HIDDEN[name].replace("{{", "{").replace("}}", "}")
    assert CANARY not in _text(html.replace("{c}", CANARY))


WIDE_KEYWORD_VISIBLE = [
    _link("color:#fff;background:#00e", "color:inherit"),
    _nest("color-scheme:light;" + WHITE_ON_WHITE, "color:initial"),
    _nest("color-scheme:normal;" + WHITE_ON_WHITE, "color:initial"),
    '<meta name="color-scheme" content="light">' + _nest(WHITE_ON_WHITE, "color:initial"),
    _nest("color-scheme:dark;" + DARK, "color:inherit"),
    _nest("-webkit-text-fill-color:#fff;background:#000;color:#fff", "fill:#fff"),
    '<svg style="background:#000;color:#fff"><text '
    'style="fill:#fff;-webkit-text-fill-color:initial">{c}</text></svg>',
    _nest(DARK_TEXT, "color:#fff;color:inherit"),
    _nest(DARK_TEXT, "color:#fff;color:unset"),
    _nest(DARK_TEXT, "color:#fff;color:currentcolor"),
    _nest(DARK, "color:inherit"),
    _nest(DARK, "color:unset"),
    _nest(WHITE_ON_WHITE, "color:initial"),
    _nest(WHITE_ON_WHITE, "color:#fff;color:initial"),
    '<span style="color:initial;background:#fff">{c}</span>',
    _link(WHITE_ON_WHITE, "color:initial"),
    _link(DARK, "color:inherit"),
    _nest(DARK, "background:initial;color:#fff"),
    _nest(DARK, "background-color:unset"),
    _nest(DARK, "background-color:revert"),
    _nest(DARK, "background:revert"),
    _nest(DARK, "background:inherit"),
    _nest(DARK, "background-color:inherit"),
    _nest(DARK, "background-image:initial"),
    '<span style="color:#fff;background:#000;background-image:unset">{c}</span>',
    '<span style="-webkit-text-fill-color:initial;color:#000;background:#fff">{c}</span>',
    _nest(
        "-webkit-text-fill-color:#fff;background:#000;color:#fff", "-webkit-text-fill-color:inherit"
    ),
]


@pytest.mark.parametrize("visible", WIDE_KEYWORD_VISIBLE)
def test_a_css_wide_keyword_that_resolves_to_a_contrasting_colour_is_kept(visible: str) -> None:
    html = visible.replace("{{", "{").replace("}}", "}").replace("{c}", CANARY)
    assert CANARY in _text(html)


def test_a_leaked_inheritance_marker_fails_closed() -> None:
    assert html_module._camouflaged(INHERITED, None)
    assert html_module._State(fill=INHERITED).soft_hidden
    assert html_module._State(text_fill=INHERITED).soft_hidden
    assert html_module._camouflaged("leaked", None)


def test_a_system_colour_marker_resolves_with_the_scheme_of_the_element_that_reads_it() -> None:
    white = (255, 255, 255)
    assert not html_module._camouflaged(CANVAS_TEXT, white)
    assert html_module._camouflaged(CANVAS_TEXT, white, dark=True)
    assert not html_module._camouflaged(None, white, dark=True)  # light dark: black on white
    assert html_module._camouflaged(None, white, dark=True, dark_only=True)
    assert not html_module._camouflaged(None, white)
    assert html_module._camouflaged(CANVAS_TEXT, None, dark=True)
    assert not html_module._camouflaged(None, None, dark=True)
    assert html_module._camouflaged(None, None, dark=True, dark_only=True)  # a light canvas
    assert not html_module._camouflaged(None, None, True, True, canvas_dark=True)
    assert html_module._camouflaged(CANVAS_TEXT, None, dark=True, canvas_dark=True)
    assert not html_module._camouflaged("system:windowtext", white, dark=True)
    assert html_module._camouflaged("system:windowtext", white, dark=True, dark_only=True)
    for explicit in ((0, 0, 0), white):
        assert html_module._camouflaged(explicit, None, True, True, canvas_dark=True)
        assert html_module._camouflaged(explicit, None, True, True, canvas_may_be_dark=True)
        assert not html_module._camouflaged(explicit, None, dark=True) or explicit == white
    for slot in ("color", "fill", "text_fill"):
        kwargs: dict[str, Any] = {"background": white, "color": (0, 0, 0), slot: CANVAS_TEXT}
        assert not html_module._State(**kwargs).soft_hidden
        assert html_module._State(**kwargs, dark=True).soft_hidden


SYSTEM_COLOURS = [
    "windowtext",
    "canvastext",
    "buttontext",
    "fieldtext",
    "infotext",
    "menutext",
    "captiontext",
    "marktext",
    "window",
    "canvas",
    "field",
    "linktext",
    "-webkit-link",
    "visitedtext",
    "activetext",
    "-webkit-activelink",
]
LIGHT_WHITE = ("window", "canvas", "field")
DARK_SCHEME, ON_WHITE = "color-scheme:dark;", "background:#fff;"
SCHEME_LINK = '<a href="https://example.com/">{c}</a>'


def _shown(html: str) -> bool:
    return CANARY in _text(html.replace("{c}", CANARY))


def test_every_evaluated_system_colour_is_read_per_scheme() -> None:
    from mailferret.content.css import _SYSTEM_COLORS

    assert sorted(SYSTEM_COLOURS) == sorted(_SYSTEM_COLORS)


@pytest.mark.parametrize("name", SYSTEM_COLOURS)
def test_a_system_text_colour_is_unknown_under_dark(name: str) -> None:
    hidden = _nest(DARK_SCHEME + ON_WHITE, f"color:{name}")
    assert not _shown(hidden)
    assert not _shown(_nest(DARK_SCHEME + ON_WHITE + "color:#000", f"color:{name}"))
    assert not _shown(_nest(ON_WHITE, f"color-scheme:dark;color:{name}"))
    assert not _shown(
        '<meta name="color-scheme" content="dark">' + _nest(ON_WHITE, f"color:{name}")
    )
    assert _shown(_nest(DARK_SCHEME + ON_WHITE, "color:#000"))  # a readable colour of its own


@pytest.mark.parametrize("name", SYSTEM_COLOURS)
def test_a_system_text_colour_keeps_its_light_value_without_dark(name: str) -> None:
    for scheme in ("", "color-scheme:light;", "color-scheme:normal;", "color-scheme:only light;"):
        assert _shown(_nest(scheme + ON_WHITE, f"color:{name}")) is (name not in LIGHT_WHITE)


@pytest.mark.parametrize("name", SYSTEM_COLOURS)
def test_a_system_text_fill_is_unknown_under_dark(name: str) -> None:
    parent = ON_WHITE + "color:#000;"
    assert not _shown(_nest(DARK_SCHEME + parent, f"-webkit-text-fill-color:{name}"))
    assert _shown(_nest(parent, f"-webkit-text-fill-color:{name}")) is (name not in LIGHT_WHITE)
    assert _shown(_nest(DARK_SCHEME + parent, "-webkit-text-fill-color:#000"))


@pytest.mark.parametrize("name", SYSTEM_COLOURS)
def test_a_system_svg_fill_is_unknown_under_dark(name: str) -> None:
    def svg(scheme: str, fill: str) -> str:
        style = f"{scheme}{ON_WHITE}color:#000"
        return f'<svg style="{style}"><text style="fill:{fill}">{{c}}</text></svg>'

    assert not _shown(svg(DARK_SCHEME, name))
    assert _shown(svg("", name)) is (name not in LIGHT_WHITE)
    assert _shown(svg(DARK_SCHEME, "#000"))


BACKGROUND_FORMS = [
    "background:{n}",
    "background-color:{n}",
    "background:{n} url(x.png)",
    "background:url(x.png) {n}",
    "background:linear-gradient({n},{n})",
    "background:linear-gradient(to right,#fff,{n})",
    "background-image:linear-gradient({n},#fff)",
    "background:radial-gradient({n},{n}),#fff",
]


@pytest.mark.parametrize("form", BACKGROUND_FORMS)
@pytest.mark.parametrize("name", ["canvas", "window", "field", "windowtext", "linktext"])
def test_a_system_background_is_unknown_under_dark(form: str, name: str) -> None:
    declared = form.format(n=name)
    assert not _shown(_nest(DARK_SCHEME, f"color:#000;{declared}"))
    assert not _shown(f'<span style="{DARK_SCHEME}color:#000;{declared}">{{c}}</span>')
    assert not _shown(
        f'<style>.k{{{declared}}}</style><div style="{DARK_SCHEME}color:#000">'
        '<span class="k">{c}</span></div>'
    )
    assert not _shown(_nest(DARK_SCHEME + declared, "color:#000"))  # the child sits on it


@pytest.mark.parametrize("form", BACKGROUND_FORMS)
def test_a_system_background_keeps_its_light_value_without_dark(form: str) -> None:
    for scheme in ("", "color-scheme:light;"):
        assert _shown(_nest(scheme, "color:#000;" + form.format(n="canvas")))
        assert _shown(_nest(scheme + form.format(n="field"), "color:#000"))
    assert not _shown(_nest("", "color:#fff;" + form.format(n="canvas")))


def test_a_later_background_clears_the_system_colour_flag() -> None:
    assert _shown(_nest(DARK_SCHEME, "color:#000;background:canvas;background:#fff"))
    assert _shown(_nest(DARK_SCHEME, "color:#000;background-color:canvas;background-color:#fff"))
    assert _shown(_nest(DARK_SCHEME + "background:canvas", "color:#000;background:#fff"))


UNDECLARED_ON_WHITE = '<div style="background:#fff">{c}</div>'
META = '<meta name="color-scheme" content="{}">'
ROOT_DARK = {
    "meta_dark": META.format("dark") + UNDECLARED_ON_WHITE,
    "meta_only_dark": META.format("only dark") + UNDECLARED_ON_WHITE,
    "meta_comma": META.format("light, dark") + UNDECLARED_ON_WHITE,
    "meta_supported": '<meta name="supported-color-schemes" content="dark">' + UNDECLARED_ON_WHITE,
    "html_style": '<html style="color-scheme:dark"><body>' + UNDECLARED_ON_WHITE,
    "body_style": '<body style="color-scheme:dark">' + UNDECLARED_ON_WHITE,
    "body_background": '<body style="color-scheme:dark;background:#fff">{c}</body>',
    "root_rule": "<style>:root{color-scheme:dark}</style>" + UNDECLARED_ON_WHITE,
    "root_rule_escaped": "<style>:ROOT{color\\-scheme:dark}</style>" + UNDECLARED_ON_WHITE,
    "html_rule": "<style>html{color-scheme:dark}</style>" + UNDECLARED_ON_WHITE,
    "body_rule": "<style>body{color-scheme:dark}</style>" + UNDECLARED_ON_WHITE,
    "root_rule_important": "<style>:root{color-scheme:dark!important}</style>"
    + UNDECLARED_ON_WHITE,
    "root_beats_html_by_specificity": "<style>:root{color-scheme:dark}html{color-scheme:light}"
    "</style>" + UNDECLARED_ON_WHITE,
    "scheme_from_a_variable": '<div style="color-scheme:var(--x)">'
    + UNDECLARED_ON_WHITE
    + "</div>",
    "unmodelled_class": "<style>.a .dark{color-scheme:dark}</style>" + UNDECLARED_ON_WHITE,
    "unmodelled_universal": "<style>*{color-scheme:dark}</style>" + UNDECLARED_ON_WHITE,
    "unmodelled_html_root": "<style>html:root{color-scheme:dark}</style>" + UNDECLARED_ON_WHITE,
    "unmodelled_in_a_list": "<style>div,body>p{color-scheme:dark}</style>" + UNDECLARED_ON_WHITE,
    "media_query": "<style>@media (prefers-color-scheme:dark){:root{color-scheme:dark}}</style>"
    + UNDECLARED_ON_WHITE,
    "supports_block": "<style>@supports (color:red){body.x{color-scheme:dark}}</style>"
    + UNDECLARED_ON_WHITE,
}


@pytest.mark.parametrize("name", sorted(ROOT_DARK))
def test_an_undeclared_text_colour_is_unknown_where_dark_is_declared_at_the_root(
    name: str,
) -> None:
    assert not _shown(ROOT_DARK[name])


ROOT_LIGHT = {
    "nothing": UNDECLARED_ON_WHITE,
    "scheme_inherit": '<div style="color-scheme:inherit;background:#fff">{c}</div>',
    "light": '<div style="color-scheme:light;background:#fff">{c}</div>',
    "normal": '<div style="color-scheme:normal;background:#fff">{c}</div>',
    "only_light": '<div style="color-scheme:only light;background:#fff">{c}</div>',
    "meta_light": META.format("light") + UNDECLARED_ON_WHITE,
    "meta_normal": META.format("normal") + UNDECLARED_ON_WHITE,
    "meta_unrelated": '<meta name="viewport" content="dark">' + UNDECLARED_ON_WHITE,
    "root_rule_light": "<style>:root{color-scheme:light}</style>" + UNDECLARED_ON_WHITE,
    "media_without_scheme": "<style>@media (prefers-color-scheme:dark){body{color:#fff}}</style>"
    + UNDECLARED_ON_WHITE,
    "explicit_colour_meta": META.format("dark")
    + '<div style="color:#000;background:#fff">{c}</div>',
    "explicit_colour_root_rule": "<style>:root{color-scheme:dark}</style>"
    '<div style="color:#000;background:#fff">{c}</div>',
    "explicit_colour_inherited": META.format("dark")
    + '<div style="color:#000;background:#fff"><p>{c}</p></div>',
    "explicit_colour_sheet": "<style>:root{color-scheme:dark}p{color:#000}</style>"
    '<div style="background:#fff"><p>{c}</p></div>',
    "no_background": META.format("light dark") + "<p>{c}</p>",
    "no_background_link": META.format("light dark") + "<p>" + SCHEME_LINK + "</p>",
    "no_background_html_dark": '<html style="color-scheme:dark"><body><p>{c}</p>',
    "light_media_query_in_an_at_rule": "<style>@supports (x:y){@media (prefers-color-scheme:light)"
    "{p{color:#000}}}</style>" + UNDECLARED_ON_WHITE,
    "scheme_in_a_custom_property_name": "<style>@media print{p{--x-color-scheme:dark}}</style>"
    + UNDECLARED_ON_WHITE,
    "no_background_root_rule": "<style>:root{color-scheme:dark}</style><p>{c}</p>",
    "readable_on_dark": META.format("dark") + '<div style="color:#fff;background:#000">{c}</div>',
}


@pytest.mark.parametrize("name", sorted(ROOT_LIGHT))
def test_an_undeclared_text_colour_stays_black_without_dark_or_with_its_own_colour(
    name: str,
) -> None:
    assert _shown(ROOT_LIGHT[name])


# Where dark is preferred these pages are dark, and their unset text the user agent's light one.
ROOT_LIGHT_AND_DARK = {
    "meta_light_dark": META.format("light dark") + UNDECLARED_ON_WHITE,
    "meta_dark_light": META.format("dark light") + UNDECLARED_ON_WHITE,
    "meta_upper_case": META.format("LIGHT DARK") + UNDECLARED_ON_WHITE,
    "meta_supported_light_dark": '<meta name="supported-color-schemes" content="light dark">'
    + UNDECLARED_ON_WHITE,
    "root_rule_light_dark": "<style>:root { color-scheme: light dark }</style>"
    + UNDECLARED_ON_WHITE,
    "root_style_light_dark": '<html style="color-scheme:light dark"><body>' + UNDECLARED_ON_WHITE,
    "root_style_dark_light": '<html style="COLOR-SCHEME:Dark Light"><body>' + UNDECLARED_ON_WHITE,
    "unmodelled_rule_light_dark": "<style>*{color-scheme:light dark}</style>" + UNDECLARED_ON_WHITE,
    "element_light_dark": '<div style="color-scheme:light dark;background:#fff">{c}</div>',
    "element_over_the_light_canvas": '<div style="color-scheme:light dark">{c}</div>',
    "unreadable_with_light": '<div style="color-scheme:light foo;background:#fff">{c}</div>',
}


@pytest.mark.parametrize("name", sorted(ROOT_LIGHT_AND_DARK))
def test_a_scheme_that_admits_light_and_dark_is_judged_on_the_dark_canvas_too(name: str) -> None:
    assert not _shown(ROOT_LIGHT_AND_DARK[name])
    assert _shown(re.sub("(?i)dark|foo", "light", ROOT_LIGHT_AND_DARK[name]))


SCHEME_PER_ELEMENT = {
    "initial_then_dark_child": '<div style="color:initial"><span style="color-scheme:dark;'
    'background:#fff">{c}</span></div>',
    "canvastext_then_dark_child": '<div style="color:canvastext"><span style="color-scheme:dark;'
    'background:#fff">{c}</span></div>',
    "windowtext_then_dark_child": '<div style="color:windowtext"><span style="color-scheme:dark;'
    'background:#fff">{c}</span></div>',
    "linktext_then_dark_child": '<div style="color:linktext"><span style="color-scheme:dark;'
    'background:#fff">{c}</span></div>',
    "text_fill_then_dark_child": '<div style="-webkit-text-fill-color:windowtext">'
    '<span style="color-scheme:dark;background:#fff">{c}</span></div>',
    "svg_fill_then_dark_child": '<svg style="fill:windowtext"><text style="color-scheme:dark;'
    'background:#fff;color:#000">{c}</text></svg>',
    "initial_then_dark_grandchild": '<div style="color:initial"><div style="color-scheme:dark">'
    '<span style="background:#fff">{c}</span></div></div>',
    "dark_then_initial_below": '<div style="color-scheme:dark"><div style="color:initial">'
    '<span style="background:#fff">{c}</span></div></div>',
    "undeclared_then_dark_child": '<div><span style="color-scheme:dark;background:#fff">{c}'
    "</span></div>",
    "initial_over_no_background": '<div style="color-scheme:dark"><span style="color:initial">'
    "{c}</span></div>",
    "undeclared_over_a_light_canvas": '<div style="color-scheme:dark">{c}</div>',
    "undeclared_dark_body_over_a_light_canvas": '<body style="color-scheme:dark"><p>{c}</p></body>',
    "undeclared_dark_body_rule_over_a_light_canvas": "<style>body{color-scheme:dark}</style>"
    "<p>{c}</p>",
    "link_over_a_light_canvas": '<div style="color-scheme:dark">' + SCHEME_LINK + "</div>",
    "dark_inside_a_link": '<div style="color:#000"><a href="https://example.com/">'
    '<span style="color-scheme:dark;background:#fff">{c}</span></a></div>',
    "variable_text_colour": '<div style="color-scheme:dark;background:#fff"><span '
    'style="--c:windowtext;color:var(--c)">{c}</span></div>',
    "variable_background": '<div style="color-scheme:dark;--b:canvas"><span '
    'style="color:#000;background:var(--b)">{c}</span></div>',
    "undeclared_dark_link": '<div style="color-scheme:dark;background:#fff">'
    + SCHEME_LINK
    + "</div>",
    "visited_text_link": '<div style="color-scheme:dark;background:#fff">'
    '<a href="https://example.com/" style="color:visitedtext">{c}</a></div>',
}


@pytest.mark.parametrize("name", sorted(SCHEME_PER_ELEMENT))
def test_a_system_colour_stays_unresolved_until_the_element_that_paints_it(name: str) -> None:
    assert not _shown(SCHEME_PER_ELEMENT[name])


SCHEME_PER_ELEMENT_VISIBLE = [
    '<div style="color:initial"><span style="background:#fff">{c}</span></div>',
    '<div style="color:initial"><span style="color-scheme:light;background:#fff">{c}</span></div>',
    '<div style="color:windowtext"><span style="background:#fff">{c}</span></div>',
    '<div style="color:initial"><span style="color-scheme:dark;background:#fff;color:#000">{c}'
    "</span></div>",
    '<div style="color:initial"><span style="color-scheme:dark;background:#fff;'
    '-webkit-text-fill-color:#000;color:#000">{c}</span></div>',
    '<div style="-webkit-text-fill-color:windowtext"><span style="background:#fff">{c}</span>'
    "</div>",
    '<svg style="fill:windowtext"><text style="background:#fff;color:#000">{c}</text></svg>',
    '<div><span style="background:#fff">{c}</span></div>',
    '<div style="background:#fff">' + SCHEME_LINK + "</div>",
    '<div style="background:#fff"><span style="--c:windowtext;color:var(--c)">{c}</span></div>',
    '<div style="--b:canvas"><span style="color:#000;background:var(--b)">{c}</span></div>',
    '<html style="color-scheme:dark"><body>' + SCHEME_LINK,
    "<style>html{color-scheme:dark}</style>" + SCHEME_LINK,
    "<style>:root{color-scheme:dark}</style><p>" + SCHEME_LINK + "</p>",
    '<div style="color-scheme:dark"><span style="color:#000">{c}</span></div>',
    META.format("light dark") + '<p><a href="https://example.com/">{c}</a></p>',
]


@pytest.mark.parametrize("html", SCHEME_PER_ELEMENT_VISIBLE)
def test_a_system_colour_that_stays_readable_is_kept(html: str) -> None:
    assert _shown(html)


CANVAS_NOT_DARK = {
    "unmodelled_at_rule_elsewhere": "<style>@media print{.z{color-scheme:dark}}</style>"
    '<div style="color-scheme:dark">{c}</div>',
    "unmodelled_compound_rule": "<style>.x{color-scheme:dark} div.y.z{color-scheme:dark}</style>"
    '<div class="x">{c}</div>',
    "unmodelled_descendant_rule": "<style>div p{color-scheme:dark}</style><div><p>{c}</p></div>",
    "unmodelled_nested_rule": "<style>div{& p{color-scheme:dark}}</style><div><p>{c}</p></div>",
    "root_light_over_meta_dark": '<html style="color-scheme:light"><head>'
    '<meta name="color-scheme" content="dark"></head><body><p style="color-scheme:dark">{c}</p>',
    "root_dark_and_light": '<html style="color-scheme:dark"><body style="color-scheme:light">'
    "<p>{c}</p>",
    "root_dark_rule_and_inline_light": '<html style="color-scheme:light"><head><style>'
    "html{color-scheme:dark}</style></head><body><p>{c}</p>",
    "unmodelled_rule_may_light_the_root": META.format("dark")
    + "<style>html:not(.q){color-scheme:light}</style><p>{c}</p>",
    "meta_dark_unmodelled_scheme_rule": META.format("dark")
    + "<style>@media print{html{color-scheme:light}}</style><p>{c}</p>",
}


@pytest.mark.parametrize("name", sorted(CANVAS_NOT_DARK))
def test_the_dark_canvas_comes_only_from_the_roots_own_scheme(name: str) -> None:
    assert not _shown(CANVAS_NOT_DARK[name])


ELEMENT_SCHEME_BELOW_A_DARK_ROOT = [
    '<html style="color-scheme:dark"><body><div style="color-scheme:{}">{{c}}</div>',
    META.format("dark") + '<div style="color-scheme:{}">{{c}}</div>',
    META.format("dark") + '<body style="color-scheme:{}"><p>{{c}}</p>',
    "<style>html{{color-scheme:dark}} div{{color-scheme:{}}}</style><div>{{c}}</div>",
    '<style>:root{{color-scheme:dark}}</style><div style="color-scheme:{}">{{c}}</div>',
]


@pytest.mark.parametrize(
    "scheme", ["light", "only light", "normal", "dark", "light dark", "inherit"]
)
@pytest.mark.parametrize("html", ELEMENT_SCHEME_BELOW_A_DARK_ROOT)
def test_an_element_scheme_below_a_dark_root_ends_the_shared_canvas(html: str, scheme: str) -> None:
    assert not _shown(html.format(scheme).replace("{{", "{").replace("}}", "}"))
    link = html.format(scheme).replace("{{c}}", SCHEME_LINK).replace("{{", "{").replace("}}", "}")
    assert not _shown(link)


@pytest.mark.parametrize("colour", ["#000", "#fff", "#1e1e1e", "rgb(0 0 0 / 0.5)"])
@pytest.mark.parametrize(
    "root",
    [
        '<html style="color-scheme:dark"><body>',
        META.format("dark"),
        META.format("only dark"),
        "<style>:root{color-scheme:dark}</style>",
        "<style>html{color-scheme:dark}</style>",
    ],
)
def test_an_explicit_colour_over_no_backdrop_on_a_dark_canvas_is_unknown(
    root: str, colour: str
) -> None:
    assert not _shown(f'{root}<p style="color:{colour}">{{c}}</p>')
    assert _shown(f'{root}<p style="color:{colour};background:#fff">{{c}}</p>') is (
        colour != "#fff"
    )


@pytest.mark.parametrize("scheme", ["inherit", "unset", "initial", "revert", "light", "normal"])
def test_a_scheme_that_cannot_be_dark_keeps_text_on_white(scheme: str) -> None:
    for html in (
        f'<div style="color-scheme:{scheme};background:#fff">{{c}}</div>',
        f"<style>div{{color-scheme:{scheme}}}</style>"
        + UNDECLARED_ON_WHITE.replace("<div", "<div"),
        f'<div style="color-scheme:{scheme};background:#fff">{SCHEME_LINK}</div>',
    ):
        assert _shown(html)


PLAIN_UNDER_ROOT_DARK = [
    META.format("light dark") + "<p>{c}</p>",
    META.format("dark") + '<div><p>{c}</p><a href="https://example.com/">{c}</a></div>',
    '<html style="color-scheme:dark"><body><div><span>{c}</span></div>',
    "<style>:root{color-scheme:dark}</style><table><tr><td>{c}</td></tr></table>",
    '<html style="color-scheme:dark"><body><ul><li>'
    '<a href="https://example.com/">{c}</a></li></ul>',
]


@pytest.mark.parametrize("html", PLAIN_UNDER_ROOT_DARK)
def test_plain_text_under_a_dark_root_with_no_element_override_is_kept(html: str) -> None:
    assert _shown(html)


CANVAS_MAY_SHOW_THROUGH = {
    "meta_dark_light_subtree": META.format("dark")
    + '<div style="color-scheme:light"><p style="color:#000">{c}</p></div>',
    "meta_dark_dark_subtree": META.format("dark")
    + '<div style="color-scheme:dark"><p style="color:#000">{c}</p></div>',
    "meta_dark_sheet_light_subtree": META.format("dark")
    + '<style>.x{color-scheme:light}</style><div class="x"><p style="color:#000">{c}</p></div>',
    "root_dark_unmodelled_scheme_rule": '<html style="color-scheme:dark"><head><style>'
    "@media print{.z{color-scheme:light}}</style></head>"
    '<body><p style="color:#000">{c}</p>',
    "unmodelled_dark_rule": "<style>div p{color-scheme:dark}</style>"
    '<div><p style="color:#000">{c}</p></div>',
}


@pytest.mark.parametrize("name", sorted(CANVAS_MAY_SHOW_THROUGH))
def test_an_explicit_colour_over_no_backdrop_fails_closed_wherever_the_canvas_may_be_dark(
    name: str,
) -> None:
    html = CANVAS_MAY_SHOW_THROUGH[name]
    assert not _shown(html)
    assert _shown(html.replace('<p style="color:#000">', '<p style="color:#000;background:#fff">'))


def test_the_roots_scheme_is_not_trusted_beside_a_rule_that_may_change_it() -> None:
    html = (
        '<html style="color-scheme:dark"><head><style>@media print{.z{color-scheme:light}}'
        '</style></head><body><div class="z">{c}</div>'
    )
    assert not _shown(html)
    assert _shown(html.replace('style="color-scheme:dark"', "").replace("@media print", "@x"))


MAY_BE_DARK = META.format("dark")
OPEN_BACKDROPS = {
    "faint_white_overlay": "background:rgba(255,255,255,.01);color:#141414",
    "faint_black_gradient": "background:linear-gradient(rgba(0,0,0,.01),rgba(0,0,0,.01));"
    "color:#121212",
    "transparent_gradient": "background:linear-gradient(transparent,transparent);color:#121212",
    "image": "background-image:url(x);color:#121212",
    "image_shorthand": "background:url(x) no-repeat;color:#121212",
    "image_over_transparent": "background:transparent url(x);color:#121212",
}


@pytest.mark.parametrize("name", sorted(OPEN_BACKDROPS))
def test_a_backdrop_that_leaves_the_canvas_open_is_unknown_where_it_may_be_dark(name: str) -> None:
    div = f'<div style="{OPEN_BACKDROPS[name]}">{{c}}</div>'
    assert not _shown(MAY_BE_DARK + div)
    assert not _shown('<html style="color-scheme:dark"><body>' + div)
    assert _shown(div)
    assert _shown(f'<div style="color-scheme:light">{div}</div>')


@pytest.mark.parametrize(
    "div",
    [
        '<div style="background:#fff;color:#141414">{c}</div>',
        '<div style="background:#fff url(x);color:#141414">{c}</div>',
        '<div style="background:url(x),#fff;color:#141414">{c}</div>',
        '<div style="background:#fff linear-gradient(rgba(0,0,0,.01),rgba(0,0,0,.01));'
        'color:#141414">{c}</div>',
        '<div style="background:#fff"><p style="background:rgba(255,255,255,.01);color:#141414">'
        "{c}</p></div>",
        '<div style="background:#fff"><p style="background-image:url(x);color:#141414">{c}</p>'
        "</div>",
    ],
)
def test_a_backdrop_over_an_opaque_colour_is_kept_where_the_canvas_may_be_dark(div: str) -> None:
    assert _shown(MAY_BE_DARK + div)
    assert _shown(div)


LIGHT_ROOTS = [
    "",
    META.format("light"),
    META.format("normal"),
    '<html style="color-scheme:light"><body>',
]
LIGHT_AND_DARK_ROOTS = [
    META.format("light dark"),
    META.format("dark light"),
    '<meta name="supported-color-schemes" content="light dark">',
    "<style>:root{color-scheme:light dark}</style>",
    "<style>html{color-scheme:light dark}</style>",
    '<html style="color-scheme:light dark"><body>',
]
LIGHT_ADMITTING_ROOTS = LIGHT_ROOTS + LIGHT_AND_DARK_ROOTS
LIGHT_ADMITTING_BODIES = [
    '<p style="color:#333">{c}</p>',
    '<p><font color="#333">{c}</font></p>',
    '<a href="https://example.com/" style="color:#06c">{c}</a>',
    '<body text="#333"><p>{c}</p></body>',
    '<div style="background:#fff">{c}</div>',
    '<table bgcolor="#ffffff"><tr><td>{c}</td></tr></table>',
    '<table bgcolor="#ffffff"><tr><td><a href="https://example.com/">{c}</a></td></tr></table>',
    '<div style="color:windowtext;background:#fff">{c}</div>',
    '<div style="background:rgba(255,255,255,.5);color:#222">{c}</div>',
    '<div style="background:url(https://example.com/a.png);color:#222">{c}</div>',
    '<div style="background-image:linear-gradient(transparent,transparent);color:#222">{c}</div>',
    '<table background="https://example.com/a.png"><tr><td style="color:#222">{c}</td></tr>'
    "</table>",
    '<div style="color-scheme:light"><p style="color:#222">{c}</p></div>',
    '<div style="background:#fff;color:#000">{c}</div>',
    '<p><a href="https://example.com/">{c}</a></p>',
    '<div style="background:#fff;color:buttontext">{c}</div>',
    '<div style="color:#000;background:canvas">{c}</div>',
]


# What a dark canvas, not evaluated, leaves readable: colours that all come from the mail, and
# the user agent's own text and link colours on its own canvas.
READ_ON_BOTH_CANVASES = [
    '<div style="background:#fff;color:#000">{c}</div>',
    '<p><a href="https://example.com/">{c}</a></p>',
    "<p>{c}</p>",
    '<table bgcolor="#ffffff"><tr><td><font color="#333333">{c}</font></td></tr></table>',
    '<div style="background:#1e1e1e;color:#eeeeee">{c}</div>',
]


@pytest.mark.parametrize("body", LIGHT_ADMITTING_BODIES + READ_ON_BOTH_CANVASES)
@pytest.mark.parametrize("root", LIGHT_ROOTS)
def test_a_root_that_admits_only_light_is_judged_against_the_light_canvas(
    root: str, body: str
) -> None:
    assert _shown(root + body)


@pytest.mark.parametrize("body", READ_ON_BOTH_CANVASES)
@pytest.mark.parametrize("root", LIGHT_AND_DARK_ROOTS)
def test_a_root_that_admits_light_and_dark_keeps_what_reads_on_both(root: str, body: str) -> None:
    assert _shown(root + body)


@pytest.mark.parametrize(
    "body", [b for b in LIGHT_ADMITTING_BODIES if b not in READ_ON_BOTH_CANVASES]
)
@pytest.mark.parametrize("root", LIGHT_AND_DARK_ROOTS)
def test_a_root_that_admits_light_and_dark_hides_what_the_dark_canvas_may_hide(
    root: str, body: str
) -> None:
    assert not _shown(root + body)


@pytest.mark.parametrize("root", LIGHT_ADMITTING_ROOTS[1:])
def test_an_element_that_declares_dark_under_a_light_admitting_root_is_read_per_element(
    root: str,
) -> None:
    assert not _shown(
        root + '<div style="color:initial"><span style="color-scheme:dark;background:#fff">{c}'
        "</span></div>"
    )
    assert not _shown(
        root + '<div style="color:windowtext"><span style="color-scheme:dark;background:#fff">{c}'
        "</span></div>"
    )
    assert _shown(
        root + '<div style="color:initial"><span style="color-scheme:light;background:#fff">{c}'
        "</span></div>"
    ) is ("dark" not in root)  # dark, once admitted, stays so


LEGACY_BACKGROUNDS = {
    "table_attribute": '<table background="x.png"><tr><td style="color:#000">{c}</td></tr></table>',
    "body_attribute": '<body background="x.png"><p style="color:#000">{c}</p>',
    "cell_attribute": '<table><tr><td background="x.png" style="color:#000">{c}</td></tr></table>',
}


@pytest.mark.parametrize("name", sorted(LEGACY_BACKGROUNDS))
def test_a_legacy_background_image_leaves_the_dark_canvas_open(name: str) -> None:
    html = LEGACY_BACKGROUNDS[name]
    assert not _shown(META.format("dark") + html)
    assert not _shown('<html style="color-scheme:dark"><body>' + html)
    assert _shown(html)
    assert _shown(META.format("light") + html)
    assert not _shown(META.format("light dark") + html)
    assert _shown(META.format("dark") + html.replace('background="x.png"', 'bgcolor="#fff"'))
    assert _shown(
        META.format("dark")
        + html.replace('background="x.png"', 'background="x.png" bgcolor="#fff"')
    )


STYLE_SHEET_IMAGES = [
    "background-image:url(x.png)",
    "background:url(x.png)",
    "background:url(x.png) no-repeat",
]


@pytest.mark.parametrize("declared", STYLE_SHEET_IMAGES)
def test_an_image_from_a_style_sheet_rule_leaves_the_dark_canvas_open(declared: str) -> None:
    html = f'<style>.k{{{declared}}}</style><div class="k" style="color:#000">{{c}}</div>'
    assert not _shown(META.format("dark") + html)
    assert not _shown(META.format("light dark") + html)
    assert _shown(META.format("light") + html)
    assert _shown(html)
    opaque = f"<style>.k{{background:#fff {declared.split(':', 1)[1]}}}</style>"
    assert _shown(META.format("dark") + opaque + '<div class="k" style="color:#000">{c}</div>')


ROOT_LIGHT_LOSES = {
    "light_then_dark": '<html style="color-scheme:light;color-scheme:dark"><body>'
    '<p style="color:#000">{c}</p>',
    "dark_important_then_light": '<html style="color-scheme:dark !important;color-scheme:light">'
    '<body><p style="color:#000">{c}</p>',
    "sheet_light_inline_dark": '<html style="color-scheme:dark"><head><style>'
    'html{color-scheme:light}</style></head><body><p style="color:#000">{c}</p>',
    "sheet_dark_inline_light": '<html style="color-scheme:light"><head><style>'
    'html{color-scheme:dark}</style></head><body><p style="color:#000">{c}</p>',
    "unmodelled_important_dark": '<html style="color-scheme:light"><head><style>@media screen{'
    "html{color-scheme:dark!important}}</style></head>"
    '<body><p style="color:#000">{c}</p>',
    "unmodelled_selector_dark": '<html style="color-scheme:light"><head><style>*{color-scheme:dark}'
    '</style></head><body><p style="color:#000">{c}</p>',
}


@pytest.mark.parametrize("name", sorted(ROOT_LIGHT_LOSES))
def test_a_root_with_any_dark_only_declaration_may_have_a_dark_canvas(name: str) -> None:
    assert not _shown(ROOT_LIGHT_LOSES[name])


@pytest.mark.parametrize("reset", ["normal", "inherit", "initial", "unset", "revert"])
def test_a_root_that_resets_its_scheme_defers_to_a_dark_only_meta(reset: str) -> None:
    html = (
        f'<html style="color-scheme:{reset}"><head>{META.format("dark")}</head>'
        '<body><p style="color:#000">{c}</p>'
    )
    assert not _shown(html)
    assert not _shown(html.replace('content="dark"', 'content="light dark"'))
    assert _shown(html.replace('content="dark"', 'content="light"'))
    assert _shown(html.replace("<head>", "<head><!--").replace("</head>", "--></head>"))


def test_a_root_that_declares_light_beats_a_dark_only_meta() -> None:
    html = (
        f'<html style="color-scheme:light"><head>{META.format("dark")}</head>'
        '<body><p style="color:#000">{c}</p>'
    )
    assert _shown(html)


SHEET_LIGHT_DARK = "<style>.x{color-scheme:light dark}</style>"
THE_SHEET_ADMITS_DARK = [
    SHEET_LIGHT_DARK + '<div class="x" style="color:initial;background:#fff">{c}</div>',
    SHEET_LIGHT_DARK.replace(".x", "*") + '<div style="color:initial;background:#fff">{c}</div>',
    "<style>@media print{.q{color-scheme:light dark}}</style>"
    '<div style="color:initial;background:#fff">{c}</div>',
    '<html style="color-scheme:light dark"><body>'
    '<div style="color:initial;background:#fff">{c}</div>',
    META.format("light dark") + '<div style="color:initial;background:#fff">{c}</div>',
]


@pytest.mark.parametrize("html", THE_SHEET_ADMITS_DARK)
def test_canvastext_is_unknown_wherever_the_scheme_admits_dark_whatever_its_source(
    html: str,
) -> None:
    assert not _shown(html)
    assert _shown(html.replace("color:initial;", "color:#000;"))


@pytest.mark.parametrize("reset", ["normal", "inherit", "initial", "unset", "revert"])
def test_a_root_rule_that_resets_its_scheme_defers_to_a_dark_only_meta(reset: str) -> None:
    html = (
        f"<head>{META.format('dark')}<style>:root{{color-scheme:{reset}}}</style></head>"
        '<body><p style="color:#000">{c}</p>'
    )
    assert not _shown(html)
    assert not _shown(html.replace('content="dark"', 'content="light dark"'))
    assert _shown(html.replace('content="dark"', 'content="light"'))
    assert _shown(html.replace(f":root{{color-scheme:{reset}}}", ":root{color-scheme:light}"))


# --- content libxml2 hoists out of an element that a browser keeps it in (#245) ---------------

_LINK = '<a href="https://example.com/"'
replay = pytest.mark.skipif(
    hoisting.etree.LIBXML_VERSION[:2] != hoisting.LIBXML2_MODELLED,
    reason="the source replay models one libxml2; elsewhere the tree-only reading applies",
)
HOISTED = [
    (parent, child)
    for parent in sorted(hoisting.KNOWN_TAGS - hoisting.CHILDLESS)
    for child in sorted(hoisting.KNOWN_TAGS)
    if hoisting.closes(parent, child) and child not in hoisting.BENIGN_CLOSE.get(parent, ())
]
BENIGN = [
    (parent, child)
    for parent, children in sorted(hoisting.BENIGN_CLOSE.items())
    for child in sorted(children)
    if hoisting.closes(parent, child)
]


def _closed_early(parent: str, child: str, style: str, tail: str = "") -> str:
    context = hoisting.PROBE_CONTEXT.get(parent, "")
    return f'{context}<{parent} style="{style}">lead<{child}>{{c}}</{child}>{tail}</{parent}>'


def test_the_pairs_libxml2_closes_that_html5_nests_are_found() -> None:
    assert {("a", "table"), ("b", "p"), ("font", "center"), ("ul", "form"), ("h1", "table")} <= set(
        HOISTED
    )
    assert ("p", "table") not in HOISTED
    assert ("td", "table") not in HOISTED  # a nested table, in libxml2 too


@pytest.mark.parametrize(
    "html",
    [
        f'{_LINK} style="display:none"><table><tr><td>{{c}}</td></tr></table></a>',
        f'{_LINK} style="display:none"><table><tr><td>x</td></tr></table>{{c}}</a>',
        f'{_LINK} style="display:none"><table><tr><td>x</td></tr></table><p>{{c}}</p></a>',
        f'{_LINK} style="display:none"><p>x<table><tr><td>{{c}}</td></tr></table>',
        f'{_LINK} style="visibility:hidden"><table><tr><td>{{c}}</td></tr></table></a>',
        f'{_LINK} style="font-size:0"><table><tr><td>{{c}}</td></tr></table></a>',
        f'{_LINK} style="color:#fff;display:none"><table><tr><td style="color:#000">{{c}}'
        "</td></tr></table></a>",
        '<div><a href="https://example.com/" hidden><table><tr><td>{c}</td></tr></table></a>',
        f'<div>{_LINK} style="opacity:0"><table><tr><td>{{c}}</td></tr></table></a></div>',
    ],
)
def test_content_hoisted_out_of_a_hidden_link_is_hidden(html: str) -> None:
    result = html_to_text(html.replace("{c}", CANARY))
    assert CANARY not in result.text
    assert NOTE_HIDDEN in result.notes


@pytest.mark.parametrize(
    ("backdrop", "readable"),
    [
        ('style="background:#0000ee"', 'style="background:#0000ee;color:#ffffff"'),
        ('bgcolor="#0000ee"', 'bgcolor="#0000ee" style="color:#ffffff"'),
        ('style="background:rgb(0,0,238)"', 'style="background:rgb(0,0,238);color:#ffffff"'),
    ],
)
def test_a_table_cell_under_a_link_is_judged_with_the_link_colour(
    backdrop: str, readable: str
) -> None:
    def link(cell: str) -> str:
        return f"{_LINK}><table><tr><td {cell}>{{c}}</td></tr></table></a>"

    assert not _shown(link(backdrop))
    assert _shown(link(readable))


@pytest.mark.parametrize(
    "html",
    [
        f'{_LINK} style="text-decoration:none"><table><tr><td>{{c}}</td></tr></table></a>',
        f'{_LINK}><table style="background:#f4f4f4"><tr><td style="color:#333">{{c}}</td></tr>'
        "</table></a>",
        f"{_LINK}><table><tr><td>x</td></tr></table>{{c}}</a>",
        f'{_LINK}><img src="https://example.com/a.png" alt=a></a><table><tr><td>{{c}}</td>'
        "</tr></table>",
        '<a name="top"></a><table><tr><td>{c}</td></tr></table>',
        f'{_LINK} style="color:#fff;background:#1a73e8">Go</a>'
        "<table><tr><td>{c}</td></tr></table>",
        f'{_LINK} style="display:none">x</a> <table><tr><td>{{c}}</td></tr></table>',
        f'{_LINK} style="display:none">x</a><!-- c --><table><tr><td>{{c}}</td></tr></table>',
        f'<div>{_LINK} style="display:none">x</a></div><table><tr><td>{{c}}</td></tr></table>',
        f'<div><div>{_LINK} style="display:none"><table><tr><td>x</td></tr></table></a></div>'
        "{c}</div>",
    ],
)
def test_ordinary_links_and_tables_keep_their_text(html: str) -> None:
    result = html_to_text(html.replace("{c}", CANARY))
    assert CANARY in result.text


def test_the_text_after_a_hoisted_link_stays_outside_the_link_parent() -> None:
    html = f'<div>{_LINK} style="display:none"><table><tr><td>x</td></tr></table></a></div>{{c}}'
    assert _shown(html)


@pytest.mark.parametrize(("parent", "child"), HOISTED)
def test_every_hoisting_pair_hides_a_hidden_parents_content(parent: str, child: str) -> None:
    result = html_to_text(_closed_early(parent, child, "display:none").replace("{c}", CANARY))
    assert CANARY not in result.text
    assert NOTE_HIDDEN in result.notes


@pytest.mark.parametrize(
    ("parent", "child"),
    [(p, c) for p, c in HOISTED if c not in html_module._STRUCTURAL | html_module._NEVER_SHOWN],
)
def test_every_hoisting_pair_carries_the_parents_text_colour(parent: str, child: str) -> None:
    html = _closed_early(parent, child, "color:{colour}")
    assert not _shown(html.replace("{colour}", "#ffffff"))
    assert _shown(html.replace("{colour}", "#000000"))


@pytest.mark.parametrize(("parent", "child"), BENIGN)
def test_a_pair_html5_closes_too_does_not_carry(parent: str, child: str) -> None:
    context = hoisting.PROBE_CONTEXT.get(parent, "")
    html = f'{context}<{parent} style="display:none">x</{parent}><{child}>{CANARY}</{child}>'
    assert CANARY in _text(html)


def test_a_hidden_element_closed_by_a_listed_tag_hides_every_later_sibling() -> None:
    html = '<div><b style="display:none">x<p>one</p><span>two</span></div><p>{c}</p>'
    text = _text(html.replace("{c}", CANARY))
    # A browser opens the element again where the end of the div closed it.
    assert not any(word in text for word in ("one", "two", CANARY))


EXPLICIT = [
    '<b style="display:none">x</b><p>{c}</p>',
    '<a href="https://example.com/" style="display:none">x</a><table><tr><td>{c}</td></tr></table>',
    '<font style="display:none;font-size:0">x</font><center>{c}</center>',
    '<h2 style="color:#ffffff;background:#222222">x</h2><p style="background:#ffffff">{c}</p>',
    '<b style="display:none">x</b>\n<p>{c}</p>',
    '<b style="display:none">x</b><!-- c --><p>{c}</p>',
    '<b><i style="display:none">x</i></b><p>{c}</p>',
    '<a style="display:none">x</a><table><tr><td>{c}</td></tr></table>'
    '<a style="display:none">y</a><table><tr><td>{c}</td></tr></table>',
    '<B style="display:none">x</B ><P>{c}</P>',
    '<table><tr><td><b style="display:none">x</td><td>{c}</td></tr></table>',
]


@replay
@pytest.mark.parametrize("html", EXPLICIT)
def test_an_element_with_its_own_end_tag_hides_nothing_after_it(html: str) -> None:
    assert _shown(html)


@pytest.mark.parametrize(
    "html",
    [
        '<b style="display:none">x<p>{c}</p>',
        '<a style="display:none">x<table><tr><td>{c}</td></tr></table>',
        '<b style="display:none">x<!-- </b> --><p>{c}</p>',
        '<b style="display:none">x<script>"</b>"</script><p>{c}</p>',
        '<b style="display:none" title="</b>">x<p>{c}</p>',
        '<b style="display:none">x</i><p>{c}</p>',
        '<a style="display:none"><table><tr><td>x</td></tr></table></a>{c}',
    ],
)
def test_an_element_left_open_where_libxml2_closes_it_hides_what_follows(html: str) -> None:
    assert not _shown(html)


@pytest.mark.parametrize(
    "html",
    [
        '<a style="display:none"><textarea></a></textarea><table>{c}</table>',
        '<![CDATA[ y ]]><a style="display:none">x</a><table>{c}</table>',
        '<!--><a style="display:none">x</a><table>{c}</table>',
        '<!-- --!><a style="display:none">x</a><table>{c}</table>',
        '<xmp>y</xmp><a style="display:none">x</a><table>{c}</table>',
        '<a style="display:none" title="x>x</a><table>{c}</table>',
    ],
)
def test_where_the_tags_may_not_match_the_tree_every_adjacent_pair_counts_as_closed_early(
    html: str,
) -> None:
    assert not _shown(html)


@replay
def test_the_replay_agrees_with_the_tree_on_ordinary_mail() -> None:
    source = (
        "<!DOCTYPE html><html><head><title>t</title><style>p{}</style></head><body>"
        '<a href="https://example.com/">x</a><table><tr><td><b>y</b><p>z</p></td></tr></table>'
        "<script>if (a<b) {}</script><ul><li>one<li>two</ul></body></html>"
    )
    root, _ = html_module._parse(source)
    assert hoisting.early_closes(source, root) == {}


@replay
def test_the_replay_names_what_libxml2_closed_before_its_end_tag() -> None:
    source = "<body><div><b>x<i>y<p>z</p></div>"
    root, _ = html_module._parse(source)
    early = hoisting.early_closes(source, root)
    assert early is not None
    assert [[el.tag for el in chain] for chain in early.values()] == [["b", "i"]]


@replay
def test_an_end_tag_that_libxml2_ignores_does_not_close_the_element() -> None:
    source = "<b><div>x</b>y</div><p>z</p>"
    root, _ = html_module._parse(source)
    early = hoisting.early_closes(source, root)
    assert early is not None
    assert [[el.tag for el in chain] for chain in early.values()] == [["b"]]


def test_an_unlisted_or_unknown_sibling_is_not_carried_to() -> None:
    assert _shown('<a style="display:none" href="https://example.com/">x</a><x-y>{c}</x-y>')
    assert _shown('<x-y style="display:none">x</x-y><p>{c}</p>')
    assert _shown('<img style="display:none" src="https://example.com/a.png"><table>{c}</table>')


def test_the_carried_state_does_not_leak_into_a_sibling_subtree_of_the_parent() -> None:
    html = '<table><tr><td><b style="display:none">x</b><p>y</p></td><td>{c}</td></tr></table>'
    assert _shown(html)


def test_a_link_is_not_emitted_for_a_hoisted_hidden_link() -> None:
    html = '<a href="https://example.com/x" style="display:none"><table><tr><td>t</td></tr></table>'
    html += '<a href="https://example.com/y">y</a>'
    assert "example.com/y" not in _text(html)


def test_hoisting_checks_are_linear_in_the_siblings() -> None:
    def convert(n: int) -> None:
        html_to_text("<div>" + "<b>x</b><p>y</p>" * n + "</div>")
        html_to_text(
            "<a href='https://example.com/' style='display:none'>x</a>" + "<table></table>" * n
        )

    assert_scales_linearly(convert, 2000, 8000)


def test_the_probe_runs_only_for_known_tags() -> None:
    before = hoisting.closes.cache_info().currsize
    html_to_text("".join(f"<a{n} style='display:none'>x</a{n}><table></table>" for n in range(500)))
    assert hoisting.closes.cache_info().currsize == before


@pytest.mark.parametrize(
    ("outer", "inner", "safe"),
    [
        ("visibility:hidden", "visibility:visible", "visibility:visible"),
        ("font-size:0", "font-size:13px", "font-size:13px"),
        ("color:#ffffff", "color:#000000", "color:#000000"),
        ("color:#ffffff;background:#ffffff", "color:#000000;background:#ffffff", "color:#000000"),
    ],
)
def test_the_carried_context_only_adds_hiding_to_the_real_one(
    outer: str, inner: str, safe: str
) -> None:
    def page(outer_style: str, inner_style: str) -> str:
        return f'<div style="{outer_style}"><b style="{inner_style}">lead<p>{{c}}</p></b></div>'

    assert not _shown(page(outer, inner))
    assert not _shown(
        page(outer, inner)
        .replace("<p>", "<table><tr><td>")
        .replace("</p>", "</td></tr></table>")
        .replace("<b ", "<a ")
    )
    assert _shown(page(safe, inner))


def test_a_visible_hoisted_element_under_a_visible_parent_is_shown() -> None:
    assert _shown('<div><b style="color:#000">lead<p>{c}</p></b></div>')
    assert _shown(
        '<div style="color:#000"><a href="https://example.com/">lead<table>{c}</table></a>'
    )


CHAINS = [
    ('<b style="display:none"><i>lead<p>{c}</p></i></b>', "display:none", "display:inline"),
    ('<b><i style="display:none">lead<p>{c}</p></i></b>', "display:none", "display:inline"),
    ('<b><i style="visibility:hidden">lead<p>{c}</p></i></b>', "hidden", "visible"),
    ('<b><i style="color:#ffffff">lead<p>{c}</p></i></b>', "#ffffff", "#000000"),
    ('<a style="display:none"><p>lead<table><tr><td>{c}</td></tr></table>', "none", "inline"),
    ('<a style="color:#fff"><p>lead<table><tr><td>{c}</td></tr></table>', "#fff", "#000"),
    ('<font style="display:none"><b>lead<center>{c}</center></b></font>', "none", "inline"),
    ('<font><b style="font-size:0">lead<center>{c}</center></b></font>', "0", "13px"),
    ('<div><u><b style="display:none"><i>lead<p>{c}</p></i></b></u></div>', "none", "inline"),
]


@pytest.mark.parametrize(("html", "hiding", "shown"), CHAINS)
def test_content_libxml2_hoists_out_of_a_chain_of_last_children_is_judged_inside_it(
    html: str, hiding: str, shown: str
) -> None:
    assert not _shown(html)
    assert _shown(html.replace(hiding, shown))


@pytest.mark.parametrize(
    "html",
    [
        '<div><b style="display:none">x</b></div><p>{c}</p>',
        '<div><i style="color:#fff">x</i></div><p>{c}</p>',
        '<b><i style="display:none">x</i> </b><p>{c}</p>',
        '<b><i style="display:none">x</i>text</b><p>{c}</p>',
        "<b><i>x</i><!-- c --></b><p>{c}</p>",
        '<div><a><b style="display:none">x</b><table><tr><td>{c}</td></tr></table></a></div>',
        '<ul><li><a style="display:none">x</a></li><form>{c}</form></ul>',
    ],
)
def test_a_parent_libxml2_did_not_close_early_hides_nothing_after_it(html: str) -> None:
    assert _shown(html)


def test_the_chain_of_last_children_followed_is_bounded() -> None:
    depth = html_module._MAX_CHAIN * 4
    nested = "<i>" * depth + "x" + "</i>" * depth
    html = f'<b style="display:none">{nested}</b><p>{CANARY}</p>'
    assert CANARY not in _text(html)


@pytest.mark.parametrize(
    "html",
    [
        '<table><tr><td><font style="display:none">x</font></td><td>{c}</td></tr></table>',
        '<table><tr><td><span style="display:none">x</span></td><th>{c}</th></tr></table>',
        '<ul><li><b style="display:none">x</b></li><li>{c}</li></ul>',
    ],
)
def test_what_an_ancestor_html5_closes_closes_the_elements_inside_it_too(html: str) -> None:
    assert _shown(html)


def test_more_contexts_than_can_be_followed_hide_the_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    html = '<b style="color:#111111">lead<p>{c}</p></b>'
    assert _shown(html)
    monkeypatch.setattr(html_module, "_MAX_CONTEXTS", 0)
    assert not _shown(html)


def test_when_libxml2_cannot_be_probed_every_adjacent_pair_is_read_as_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    html = '<b style="display:none">x</b><em>{c}</em>'
    assert _shown(html)

    def fail(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError

    hoisting.closes.cache_clear()
    try:
        monkeypatch.setattr(html_module.etree, "fromstring", fail)
        assert hoisting.closes("b", "em")
        hoisting.closes.cache_clear()
        assert not _shown(html)
    finally:
        monkeypatch.undo()
        hoisting.closes.cache_clear()
    assert _shown(html)


@pytest.mark.parametrize(
    "unit",
    ["<b>x<p>y</p>", "<a ", "<a b='", "<!-- ", "<a>x</a><table></table>", "<", "</", "<textarea>"],
)
def test_reading_the_tags_of_the_source_is_linear(unit: str) -> None:
    def convert(n: int) -> None:
        source = '<a style="display:none">x</a><table></table>' + unit * n
        root, _ = html_module._parse(source)
        hoisting.early_closes(source, root)

    assert_scales_linearly(convert, 4000, 16000)


@pytest.mark.parametrize("char", ["\x0b", "\xa0", "\x1c", "\x85", chr(0x2028), chr(0x200B)])
def test_a_character_that_is_not_blank_after_an_end_tag_name_leaves_the_element_open(
    char: str,
) -> None:
    assert not _shown(f'<b style="display:none">x</b{char}><p>{{c}}</p>')


@replay
def test_a_blank_after_an_end_tag_name_closes_the_element() -> None:
    assert _shown('<b style="display:none">x</b ><p>{c}</p>')


@pytest.mark.parametrize(
    "html",
    [
        '<b style="display:none" a"b>x</b><p>{c}</p>',
        "<b style=\"display:none\" a='x'y>x</b><p>{c}</p>",
        '<b style="display:none" "a=x>x</b><p>{c}</p>',
        '<b style="display:none" a=">x</b><p>{c}</p>',
        '<b style="display:none" a=x"y>x<p>{c}</p>',
        '<b style="display:none" a=/>x<p>{c}</p>',
        # libxml2 2.11 ends a script at the first </script>, as HTML5 does not after "<!--<script>"
        pytest.param(
            '<b style="display:none">x<script><!--<script></script></b>y</script><p>{c}</p>',
            marks=replay,
        ),
        '<b style="display:none">x<style><!-- </b> --></style><p>{c}</p>',
        '<b style="display:none">x<textarea><!--</b>--></textarea><p>{c}</p>',
        '<b style="display:none">x<bé></b><p>{c}</p>',
        '<b style="display:none">x</bé><p>{c}</p>',
    ],
)
def test_where_the_scan_may_differ_from_libxml2_the_element_counts_as_left_open(html: str) -> None:
    assert not _shown(html)


@replay
@pytest.mark.parametrize(
    "html",
    [
        '<b style="display:none" a=x"y>x</b><p>{c}</p>',
        '<b style="display:none" a=/>x</b><p>{c}</p>',
        '<b style="display:none" c=d/>x</b><p>{c}</p>',
        '<b style="display:none" A=1 a=2 B>x</B><p>{c}</p>',
        '<b style="display:none" title="a&amp;b">x</b><p>{c}</p>',
        '<b style="display:none">x</b\n><p>{c}</p>',
        '<b style="display:none">x</b / ><p>{c}</p>',
        '<b style="display:none">x<script>if (a<b) {}</script></b><p>{c}</p>',
        '<b style="display:none">x<!-- </b> -->y</b><p>{c}</p>',
        '<b style="display:none">&lt;/b&gt;x</b><p>{c}</p>',
    ],
)
def test_where_the_scan_agrees_with_libxml2_an_end_tag_closes_the_element(html: str) -> None:
    assert _shown(html)


def test_an_unmodelled_libxml2_is_not_trusted_and_the_tree_alone_decides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hoisting.etree, "LIBXML_VERSION", (2, 12, 0))
    source = '<b style="display:none">x</b><p>{c}</p>'
    root, _ = html_module._parse(source)
    assert hoisting.early_closes(source, root) is None
    assert not _shown(source)


@replay
def test_the_source_replay_gives_up_at_the_deadline() -> None:
    source = "<b>x</b><p>y</p>" * 600
    root, _ = html_module._parse(source)
    with pytest.raises(html_module.Expired):
        hoisting.early_closes(source, root, lambda: True)
    result = html_to_text(source, expired=lambda: True)
    assert NOTE_LIMIT_DEADLINE in result.notes


@pytest.mark.parametrize(
    "unit",
    ["</i>", "<b>", "<div>", "<div></b>", "<a b=c d=e f=g>", "&amp;", "<!-- c -->"],
)
def test_the_replay_of_end_tags_is_linear(unit: str) -> None:
    def convert(n: int) -> None:
        source = "<b><div>" + unit * n + "</b>" * n
        root, _ = html_module._parse(source)
        hoisting.early_closes(source, root)

    assert_scales_linearly(convert, 3000, 12000)


JUNK = st.lists(
    st.sampled_from(
        [" ", '"', "'", "=", "/", ">", "a", "x", " a=", "</b>", "\x0b", "\xa0", "<", "<!--", "-->"]
    ),
    max_size=6,
).map("".join)


@settings(max_examples=300, deadline=None)
@given(junk=JUNK, tail=JUNK)
def test_the_replay_never_reads_an_end_tag_that_libxml2_took_for_text(junk: str, tail: str) -> None:
    source = f'<b style="display:none"{junk}>x{tail}</b><p>m</p>'
    root, _ = html_module._parse(clean_text(source)[0])
    early = hoisting.early_closes(clean_text(source)[0], root, original=source)
    if early is None:
        return
    taken_for_text = etree_text(root).count("</b>")
    closed = not any(el.tag == "b" for el in early)
    assert not closed or source.count("</b>") > taken_for_text


def etree_text(root: Any) -> str:
    """Text, attribute values and comments of a tree, where a ``</b>`` is not an end tag."""
    from lxml import etree

    parts = []
    for node in root.iter():
        if isinstance(node.tag, str):
            parts.append(node.text or "")
            parts.extend(node.attrib.values())
        elif node.tag is etree.Comment:
            parts.append(node.text or "")
        parts.append(node.tail or "")
    return "".join(parts)


def _agrees(read: str, parsed: str) -> bool:
    scan = hoisting._scan(read, None)
    assert scan is not None
    root, _ = html_module._parse(parsed)
    tree = [e for e in root.iter() if isinstance(e.tag, str) and e.tag not in hoisting.TRANSPARENT]
    return hoisting._agrees(scan, tree, root)


@pytest.mark.parametrize(
    ("read", "parsed", "agree"),
    [
        ("<b a=1>x &amp; y</b>", "<b a=1>x &amp; y</b>", True),
        ("<b a=1>x</b>", "<b a=1>x</b>", True),
        ("<b a=1>x</b>", "<b a=2>x</b>", False),
        ("<b a=1>x</b>", "<b a=1 c=3>x</b>", False),
        ("<b>x</b>", "<b>y</b>", False),
        ("<b>x</b><i>z</i>", "<b>x</b>", False),
        ("<b>x</b>", "<i>x</i>", False),
        ("<b>x</b>&lt;/a&gt;", "<b>x</b>", False),
        ("<script>a</script>", "<script>b</script>", False),
        ("<b>x</b>", "<b>x</b>\n  ", True),
    ],
)
def test_the_scan_is_trusted_only_where_it_read_the_tree_libxml2_built(
    read: str, parsed: str, agree: bool
) -> None:
    assert _agrees(read, parsed) is agree


PAGE_ENDS = [
    "</body>",
    "</BODY>",
    "</Body >",
    "</body\n>",
    '</body class="a>b">',
    "</body/>",
    "</html>",
    "</HTML foo>",
    "</html\t>",
    "</body></html>",
    "</html></body>",
]
HIDING = [
    '<b style="display:none">x{e}SECRET',
    '<div style="display:none">x{e}<p>SECRET</p></div>',
    '<div style="display:none">x{e}<body>SECRET',
    '<div style="display:none">x{e}<html><body><p>SECRET</p>',
    '<span style="color:#fff">x{e}SECRET',
    '<div style="font-size:0">x{e}<p>SECRET</p>',
    '<div style="display:none"><p>x{e}<div>SECRET</div></p>',
    '<a href="https://example.com/" style="display:none">x<table><tr><td>y</td></tr></table>'
    "{e}SECRET",
    '<font style="display:none">x<center>y{e}SECRET',
    '<ul style="display:none"><li>x{e}<li>SECRET',
]


@pytest.mark.parametrize("end", PAGE_ENDS)
@pytest.mark.parametrize("shape", HIDING)
def test_a_page_end_tag_does_not_leave_a_hidden_element(shape: str, end: str) -> None:
    result = html_to_text(shape.format(e=end))
    assert "SECRET" not in result.text
    assert NOTE_HIDDEN in result.notes


@pytest.mark.parametrize("end", PAGE_ENDS)
@pytest.mark.parametrize("shape", HIDING)
def test_the_page_end_tags_are_renamed_before_libxml2_reads_them(
    shape: str, end: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(html_module, "_drop_after_body", lambda root: False)
    result = html_to_text("<p>Hello</p>" + shape.format(e=end))
    assert NOTE_PARSE_FAILED not in result.notes
    assert result.text.startswith("Hello")
    assert "SECRET" not in result.text


@pytest.mark.parametrize("end", PAGE_ENDS)
@pytest.mark.parametrize("shape", HIDING)
def test_what_libxml2_puts_after_the_body_is_dropped_where_the_tags_were_not_renamed(
    shape: str, end: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(html_module, "_unend", lambda source, expired=None: source)
    result = html_to_text("<p>Hello</p>" + shape.format(e=end))
    assert NOTE_PARSE_FAILED not in result.notes
    assert result.text.startswith("Hello")
    assert "SECRET" not in result.text


def test_a_hidden_element_closed_by_its_own_tag_does_not_hide_what_follows() -> None:
    assert _text('<div style="display:none">x</div></body>SECRET</html>') == "SECRET"
    assert _text('<table><tr><td style="display:none">x</body><td>SECRET</table>') == "SECRET"


@pytest.mark.parametrize(
    "html",
    [
        "<html><body><p>Hello</p></body></html>",
        "<html><body><p>Hello</p></body>\n</html>\n",
        "<html><head><title>t</title></head><BODY><p>Hello</p></BODY></HTML>",
        "<p>Hello</p></body></html>",
        "<html><body><p>Hello</p></body><!-- end --></html>",
    ],
)
def test_ordinary_mail_with_its_page_end_tags_is_unchanged(html: str) -> None:
    result = html_to_text(html)
    assert result.text == "Hello"
    assert NOTE_HIDDEN not in result.notes


def test_text_after_a_page_end_tag_is_kept_where_nothing_hides_it() -> None:
    assert _text("<body><p>Hello</p></body>\n<p>after</p></html>") == "Hello\n\nafter"
    assert _text("<p>Hello</p></html>after") == "Hello\n\nafter"


def test_text_a_page_end_tag_hides_with_nothing_to_drop_is_not_noted() -> None:
    assert NOTE_HIDDEN not in html_to_text("<body>a</body></html>").notes


_PARTS = ["<", "/", "</", "</b", "</body", "</html", "ody", "tml", ">", " ", "x", "<p>", "<div>"]
PAGE_PARTS = st.sampled_from([*_PARTS, "<body>"])
QUOTING_PARTS = st.sampled_from(
    [
        *_PARTS,
        "<body>",
        '"',
        "'",
        "=",
        "<a ",
        "<img alt=",
        "<xmp>",
        "</xmp>",
        "<textarea>",
        "</textarea>",
        "<title>",
        "<script>",
        "</script>",
        "<!--",
        "-->",
        "<!",
        "<?",
    ]
)


END_PARTS = st.sampled_from(["</body", "</html", "</BODY", "/", ">", " ", "x", "ody", "</p>"])


@FUZZ
@given(st.lists(END_PARTS, max_size=40))
def test_no_page_end_tag_survives_the_renaming_outside_quotes_and_start_tags(
    parts: list[str],
) -> None:
    assert not re.search(r"</(?:body|html)", html_module._unend("".join(parts)), re.IGNORECASE)


@FUZZ
@given(st.lists(QUOTING_PARTS, max_size=40))
def test_nothing_is_left_after_the_body_once_the_page_end_tags_are_renamed(
    parts: list[str],
) -> None:
    root, _ = html_module._parse(html_module._unend("".join(parts)))
    if root is not None:
        assert html_module._drop_after_body(root) is False


KEPT = [
    '<img alt="a</body>b" src="https://example.com/i.png">',
    "<img alt='a</html>b' src=\"https://example.com/i.png\">",
    '<a href="https://example.com/q?x=</html>">link</a>',
    "<a href=https://example.com/</body>>link</a>",
    "<xmp>c</body>d</xmp>",
    "<textarea>c</html>d</textarea>",
    "<title>c</body>d</title>",
    '<p title="x>y</body>z">t</p>',
]


@pytest.mark.parametrize("html", KEPT)
def test_page_end_tags_in_a_value_or_a_text_element_are_not_renamed(html: str) -> None:
    assert html_module._unend(html + "</body></html>") == html + "</x-body></x-html>"


def test_the_text_and_links_of_a_mail_quoting_a_page_end_tag_are_unchanged() -> None:
    text = _text(
        '<p><img alt="a</body>b" src="https://example.com/i.png">'
        '<a href="https://example.com/q?x=</html>">link</a></p></body></html>'
    )
    assert "[image: a</body>b]" in text
    assert "https://example.com/q?x=</html>" in text


@replay
def test_the_text_of_a_textarea_quoting_a_page_end_tag_is_unchanged() -> None:
    assert "c</body>d" in _text("<textarea>c</body>d</textarea></body></html>")


@pytest.mark.parametrize(
    "html",
    [
        '<div style="display:none">x<img alt="</body>">{e}SECRET',
        '<div style="display:none"><a title="</body>">x</a>{e}SECRET',
        '<div style="display:none">x<!-- </body> -->{e}SECRET',
        '<div style="display:none">x<script>"</body>"</script>{e}SECRET',
        '<div style="display:none">x<a<b </body>>{e}SECRET',
        '<div style="display:none">x</body foo=">">{e}SECRET',
    ],
)
@pytest.mark.parametrize("end", ["</body>", "</html>"])
def test_what_is_read_as_a_value_or_a_comment_does_not_hide_the_real_page_end(
    html: str, end: str
) -> None:
    assert "SECRET" not in _text(html.format(e=end))


@pytest.mark.parametrize(
    "html",
    [
        '<p class="h">SECRET</p></body><style>.h{display:none}</style>',
        '<p class="h">SECRET</p></body><p>x<style>.h{display:none}</style></p>',
    ],
)
def test_a_style_sheet_after_the_body_still_applies_where_the_net_catches_it(
    html: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(html_module, "_unend", lambda source, expired=None: source)
    result = html_to_text("<p>Hello</p>" + html)
    assert NOTE_PARSE_FAILED not in result.notes
    assert result.text.startswith("Hello")
    assert "SECRET" not in result.text


@pytest.mark.parametrize("end", ["</body>", "</body></html>", "</html>"])
def test_a_style_sheet_after_the_page_end_keeps_its_rules_when_the_end_tag_is_renamed(
    end: str,
) -> None:
    assert "SECRET" not in _text(f'<p class="h">SECRET</p>{end}<style>.h{{display:none}}</style>')


@pytest.mark.parametrize(
    "unit",
    ["</body ", "<a b='", '<a b="</body>"', "<xmp>", "<!-- ", "<", "</", "<textarea>", "<a b c d "],
)
def test_renaming_the_page_end_tags_is_linear(unit: str) -> None:
    assert_scales_linearly(lambda n: html_module._unend("</body>" + unit * n), 4000, 16000)


def test_renaming_the_page_end_tags_gives_up_at_the_deadline() -> None:
    with pytest.raises(html_module.Expired):
        html_module._unend("<a>" * 50000 + "</body>", lambda: True)


TEXT_ELEMENTS = ["textarea", "title", "xmp", "iframe", "noembed", "noframes", "script", "style"]
SELF_CLOSED = ["<{n}/>", "<{n} />", "<{n}\n/>", '<{n} a="b"/>', "<{n} a/>", "<{n} a=b />"]
DOUBTFUL = ["<{n} / >", "<{n}/ >", "<{n}\n/\n>", '<{n} a="b"/ >']
OPEN = [
    "<{n}>",
    "<{n} a=b/ >",
    "<{n} a=b>",
    '<{n} a="x/>y">',
    "<{n} a=b/>",
    "<{n} a= />",
    "<{n} a=/>",
    "<{n}/a>",
]


@pytest.mark.parametrize("end", ["</body>", "</html>"])
@pytest.mark.parametrize("form", SELF_CLOSED)
@pytest.mark.parametrize("name", TEXT_ELEMENTS)
def test_a_page_end_tag_after_a_self_closed_text_element_is_renamed(
    name: str, form: str, end: str
) -> None:
    source = f'<b style="display:none">x{form.format(n=name)}{end}SECRET'
    assert html_module._unend(source).count("</x-") == 1
    assert end.replace("</", "</x-") in html_module._unend(source)


@pytest.mark.parametrize("end", ["</body>", "</html>"])
@pytest.mark.parametrize("form", SELF_CLOSED)
@pytest.mark.parametrize("name", TEXT_ELEMENTS)
def test_a_hidden_element_stays_hidden_past_a_self_closed_text_element(
    name: str, form: str, end: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(html_module, "_drop_after_body", lambda root: False)
    result = html_to_text(f'<p>Hello</p><b style="display:none">x{form.format(n=name)}{end}SECRET')
    assert NOTE_PARSE_FAILED not in result.notes
    assert result.text.startswith("Hello")
    assert "SECRET" not in result.text


@pytest.mark.parametrize("form", OPEN)
@pytest.mark.parametrize("name", TEXT_ELEMENTS)
def test_a_text_element_not_self_closed_keeps_its_page_end_tag_text(name: str, form: str) -> None:
    html = f"{form.format(n=name)}c</body>d</{name}>"
    expected = html.replace("</b", "</x-b") if name in ("script", "style") else html
    assert html_module._unend(html) == expected


@pytest.mark.parametrize("end", ["</body>", "</html>"])
@pytest.mark.parametrize("form", [*DOUBTFUL, *OPEN])
@pytest.mark.parametrize("name", TEXT_ELEMENTS)
def test_the_page_end_tag_after_the_text_of_an_element_is_renamed_whatever_closes_it(
    name: str, form: str, end: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(html_module, "_drop_after_body", lambda root: False)
    for hidden in (
        f'<i title="</{name}>{end}SECRET">',
        f"<textarea></{name}>{end}SECRET",
        f"<title></{name}>{end}SECRET",
    ):
        source = f'<b style="display:none">x{form.format(n=name)}{hidden}'
        result = html_to_text("<p>Hello</p>" + source)
        assert NOTE_PARSE_FAILED not in result.notes
        assert result.text.startswith("Hello")
        assert "SECRET" not in result.text


@pytest.mark.parametrize(
    "html",
    [
        '<b style="display:none">x<iframe a=b/><textarea></iframe></body>SECRET',
        '<b style="display:none">x<xmp / ><title></xmp></body>SECRET',
        '<b style="display:none">x<noframes/ ><textarea></noframes></body>SECRET',
        '<b style="display:none">x<textarea / ><title></textarea></body>SECRET',
        '<b style="display:none">x<textarea a=b/><i title="</textarea></body>SECRET">',
    ],
)
def test_a_text_element_that_is_not_self_closed_does_not_hide_the_page_end(
    html: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(html_module, "_drop_after_body", lambda root: False)
    result = html_to_text("<p>Hello</p>" + html)
    assert NOTE_PARSE_FAILED not in result.notes
    assert result.text.startswith("Hello")
    assert "SECRET" not in result.text


def test_a_textarea_whose_value_ends_in_a_slash_keeps_its_text() -> None:
    assert html_module._unend("<p>Hi</p><textarea a=b/>c</body>d</textarea>") == (
        "<p>Hi</p><textarea a=b/>c</body>d</textarea>"
    )


@pytest.mark.parametrize("form", DOUBTFUL)
@pytest.mark.parametrize("name", TEXT_ELEMENTS)
def test_the_text_of_an_element_a_slash_and_blanks_may_close_is_renamed_too(
    name: str, form: str
) -> None:
    open_tag = form.format(n=name)
    assert html_module._unend(f"{open_tag}c</body>d</{name}>") == (
        f"{open_tag}c</x-body>d</{name}>"
    )


# --- text too faint to read on its backdrop (#310) ---------------------------------------------

FAINT = {
    "near_white_on_white": "background:#fff;color:#fefefe",
    "whitesmoke_on_white": "background:#fff;color:#f5f5f5",
    "near_black_on_black": "background:#000;color:#0a0a0a",
    "dark_grey_on_black": "background:#000;color:#111",
    "rgb_alpha_percent": "color:rgb(0 0 0 / 1%)",
    "rgba_legacy": "color:rgba(0,0,0,.04)",
    "hsla": "color:hsla(0,0%,0%,.02)",
    "hsl_slash": "color:hsl(0 0% 0% / 3%)",
    "hex_rgba": "background:#000;color:#fff1",
    "hex_rrggbbaa": "color:#0000000d",
    "opacity": "opacity:.05",
    "opacity_percent": "opacity:5%",
    "opacity_calc": "opacity:calc(5%)",
    "filter_opacity": "filter:opacity(.05)",
    "filter_opacity_percent": "filter:opacity(5%)",
    "webkit_filter_opacity": "-webkit-filter:opacity(5%)",
    "opacity_times_alpha": "opacity:.5;color:rgba(0,0,0,.1)",
    "opacity_times_filter": "opacity:.25;filter:opacity(.2)",
    "own_background_faded_too": "opacity:.05;background:#000;color:#fff",
    "text_fill_alpha": "-webkit-text-fill-color:rgba(0,0,0,.03)",
    "light_text_faint_on_black": "background:#000;color:rgba(255,255,255,.06)",
    "translucent_backdrop_near_the_text": "background:rgba(0,0,0,.5);color:#7d7d7d",
}
READABLE = {
    "light_grey_on_white": "background:#fff;color:#eee",
    "grey_on_white": "background:#fff;color:#999",
    "pale_grey_on_white": "background:#fff;color:#ccc",
    "dark_grey_on_black": "background:#000;color:#1a1a1a",
    "opacity": "opacity:.6",
    "opacity_percent": "opacity:60%",
    "opacity_just_above": "opacity:.06",
    "filter_opacity": "filter:opacity(.6)",
    "half_alpha": "color:rgba(0,0,0,.5)",
    "hex_rgba": "color:#0008",
    "own_background_faded_too": "opacity:.6;background:#f4f4f4;color:#333",
    "translucent_backdrop": "background:rgba(0,0,0,.5);color:#fff",
}


def _three_ways(css: str) -> list[str]:
    return [
        f'<span style="{css}">{{c}}</span>',
        f"<style>.k{{{css}}}</style><span class=k>{{c}}</span>",
        f'<style>p{{{css}}}</style><div><p style="font-size:14px">{{c}}</p></div>',
    ]


@pytest.mark.parametrize("name", sorted(FAINT))
def test_text_too_faint_on_its_backdrop_is_hidden(name: str) -> None:
    for html in _three_ways(FAINT[name]):
        result = html_to_text(html.replace("{c}", CANARY))
        assert CANARY not in result.text and NOTE_HIDDEN in result.notes, html


@pytest.mark.parametrize("name", sorted(READABLE))
def test_readable_text_near_the_threshold_is_kept(name: str) -> None:
    for html in _three_ways(READABLE[name]):
        assert _shown(html), html


SVG_FAINT = [
    '<svg><text opacity=".05">{c}</text></svg>',
    '<svg><text fill-opacity=".05">{c}</text></svg>',
    '<svg><g fill-opacity=".2"><text fill-opacity=".2">{c}</text></g></svg>',
    '<svg><text fill="rgba(0,0,0,.03)">{c}</text></svg>',
    '<svg><text filter="opacity(5%)">{c}</text></svg>',
    '<svg><g opacity=".2"><text opacity=".2">{c}</text></g></svg>',
    '<svg><text fill="#fefefe">{c}</text></svg>',
]
SVG_READABLE = [
    '<svg><text opacity=".6">{c}</text></svg>',
    '<svg><text fill-opacity=".6">{c}</text></svg>',
    '<svg><text fill="#999">{c}</text></svg>',
    '<svg><text filter="opacity(60%)">{c}</text></svg>',
    '<svg><g opacity=".8"><text opacity=".8">{c}</text></g></svg>',
]


@pytest.mark.parametrize("html", SVG_FAINT)
def test_faint_svg_text_is_hidden(html: str) -> None:
    assert not _shown(html)


@pytest.mark.parametrize("html", SVG_READABLE)
def test_readable_svg_text_is_kept(html: str) -> None:
    assert _shown(html)


def test_fill_opacity_fades_the_svg_fill_only() -> None:
    assert _shown('<div style="fill-opacity:.05"><p>{c}</p></div>')
    assert not _shown('<div style="fill-opacity:.05"><svg><text>{c}</text></svg></div>')


def test_opacity_compounds_down_the_tree() -> None:
    assert not _shown('<div style="opacity:.2"><p style="opacity:.2">{c}</p></div>')
    assert not _shown("<style>.k{opacity:.2}</style><div class=k><p class=k>{c}</p></div>")
    assert not _shown(
        '<div style="opacity:.5"><p style="filter:opacity(.3)"><b style="opacity:.3">{c}</b>'
        "</p></div>"
    )
    assert _shown('<div style="opacity:.6"><p style="opacity:.6">{c}</p></div>')


def test_a_faded_backdrop_is_judged_as_shown_not_as_painted() -> None:
    # White painted at 6% over black shows near black: black text on it is faint, though black
    # on white at 6% would not be.
    assert not _shown(
        '<div style="background:#000"><div style="opacity:.06;background:#fff;color:#000">{c}'
        "</div></div>"
    )
    assert not _shown(
        '<div style="opacity:.05"><p style="background:#000;color:#fff">{c}</p></div>'
    )
    assert _shown(
        '<div style="background:#000"><div style="opacity:.6;background:#fff;color:#000">{c}'
        "</div></div>"
    )


def test_a_backdrop_painted_between_two_fades_is_composed_exactly() -> None:
    outer = '<div style="opacity:.5;background:#000">'
    hidden = '<div style="opacity:.05;background:#fff"><p style="color:#000">{c}</p></div>'
    assert not _shown(outer + hidden + "</div>")
    assert _shown(outer + hidden.replace("opacity:.05", "opacity:.3") + "</div>")


def test_a_faded_backdrop_over_what_is_not_known_is_unknown() -> None:
    unknown = '<div style="background:oklch(70% .1 200)">{}</div>'
    inner = '<div style="background:#fff;color:#000">{c}</div>'
    faded = inner.replace("background", "opacity:.6;background")
    assert _shown(unknown.replace("{}", inner))
    assert not _shown(unknown.replace("{}", faded))
    assert not _shown(META.format("dark") + faded)
    assert _shown(faded)


LIGHT_DARK_ROOT = '<html style="color-scheme:light dark"><body>'
OVER_THE_CANVAS = '<div style="background:rgba(0,0,0,.5)">{}</div>'  # its night shade not known


@pytest.mark.parametrize(
    "inner",
    [
        '<div style="opacity:.05;background:#fff;color:#000">{c}</div>',
        '<div style="opacity:.05;background:#fff"><p style="color:#000">{c}</p></div>',
        '<div style="opacity:.05;background:#fff"><p style="background:#eee">'
        '<b style="color:#000">{c}</b></p></div>',
        '<div style="opacity:.5"><div style="opacity:.1;background:#fff;color:#000">{c}</div>'
        "</div>",
    ],
)
def test_a_faded_backdrop_known_only_on_the_light_canvas_is_unknown_on_the_dark(
    inner: str,
) -> None:
    assert not _shown(LIGHT_DARK_ROOT + OVER_THE_CANVAS.replace("{}", inner))
    assert _shown(OVER_THE_CANVAS.replace("{}", inner))  # light only: judged on the light canvas
    known = OVER_THE_CANVAS.replace("rgba(0,0,0,.5)", "#777")
    assert _shown(LIGHT_DARK_ROOT + known.replace("{}", inner))


def test_unset_text_on_a_dark_canvas_is_not_evaluated_once_faded() -> None:
    dark = '<html style="color-scheme:dark"><body>'
    assert _shown(dark + "<p>{c}</p>")
    assert not _shown(dark + '<p style="opacity:.6">{c}</p>')
    assert not _shown(META.format("light dark") + '<p style="opacity:.6">{c}</p>')
    assert _shown(META.format("light") + '<p style="opacity:.6">{c}</p>')


def test_faint_link_text_is_hidden_against_every_link_colour() -> None:
    assert not _shown('<div style="opacity:.05"><a href="https://example.com/">{c}</a></div>')
    assert _shown('<div style="opacity:.6"><a href="https://example.com/">{c}</a></div>')


# --- filters and blend modes (#310) ------------------------------------------------------------

FILTER_HIDDEN = {
    "brightness_zero": "color:#fff;background:#000;filter:brightness(0)",
    "brightness_mild": "color:#d5d5d5;filter:brightness(1.2)",  # white on white
    "contrast_zero": "filter:contrast(0)",
    "invert": "filter:invert(1)",
    "grayscale_onto_its_grey": "color:#0f0;filter:grayscale(1)",
    "hue_rotate": "color:#f00;filter:hue-rotate(180deg)",
    "large_blur": "filter:blur(5px)",
    "url": "filter:url(#f)",
    "unknown_function": "filter:wobble(1)",
    "repeated_opacity": "filter:opacity(.5) opacity(.5)",
    "unresolved_variable": "filter:var(--f)",
    "screen": "mix-blend-mode:screen",
    "difference": "mix-blend-mode:difference",
    "blend_variable": "mix-blend-mode:var(--m)",
    "background_multiply": "background-blend-mode:multiply",
    "backdrop_invert": "backdrop-filter:invert(1)",
    "webkit_backdrop_invert": "-webkit-backdrop-filter:invert(1)",
}
FILTER_KEPT = {
    "none": "filter:none",
    "small_blur": "filter:blur(1px)",
    "drop_shadow": "filter:drop-shadow(1px 1px 2px #000)",
    "opacity_and_shadow": "filter:opacity(.8) drop-shadow(0 0 1px #333)",
    "normal": "mix-blend-mode:normal",
    "blend_variable_normal": "--m:normal;mix-blend-mode:var(--m)",
    "background_normal": "background-blend-mode:normal",
    "no_backdrop_filter": "backdrop-filter:none",
    "isolation": "isolation:isolate",
}


@pytest.mark.parametrize("name", sorted(FILTER_HIDDEN))
def test_a_filter_or_blend_mode_that_may_hide_text_hides_it(name: str) -> None:
    css = FILTER_HIDDEN[name]
    assert not _shown(f'<div style="background:#fff"><span style="{css}">{{c}}</span></div>')
    if "var(" not in css:
        assert not _shown(f"<style>.k{{{css}}}</style><span class=k>{{c}}</span>")


@pytest.mark.parametrize("name", sorted(FILTER_KEPT))
def test_a_benign_filter_or_blend_mode_keeps_text(name: str) -> None:
    css = FILTER_KEPT[name]
    assert _shown(f'<div style="background:#fff"><span style="{css}">{{c}}</span></div>')
    if "var(" not in css:
        assert _shown(f"<style>.k{{{css}}}</style><span class=k>{{c}}</span>")


def test_the_alt_text_of_a_filtered_image_follows_the_filter() -> None:
    image = '<img src="https://example.com/a.png" alt="{c}" style="filter:FILTER">'
    assert _shown(image.replace("FILTER", "blur(1px)"))
    assert not _shown(image.replace("FILTER", "grayscale(1)"))


# --- clipped boxes and lines, spacing, compounding sizes and scales ----------------------------

CLIPPED_HIDDEN = {
    "two_px_box": "width:2px;height:2px;overflow:hidden",
    "short_box": "height:3px;overflow:hidden",
    "half_em_box": "height:.5em;overflow:hidden",
    "eight_px_box": "height:8px;overflow:hidden",
    "narrow_column": "width:6pt;overflow:hidden",
    "max_height": "max-height:2px;overflow:hidden",
    "bare_number_box": "height:1;overflow:hidden",
    "scrolling_box": "height:4px;overflow:auto",
    "line_height_zero": "line-height:0;overflow:hidden",
    "line_height_px": "line-height:8px;overflow:hidden",
    "line_height_half": "line-height:.5;overflow:hidden",
    "line_height_percent": "line-height:20%;overflow:hidden",
    "line_height_viewport": "line-height:1vh;overflow:hidden",
    "line_height_calc": "line-height:calc(1px + 1px);overflow:hidden",
    "font_line_height": "font:12px/0 a;overflow:hidden",
    "font_line_height_spaced": "font:12px / 0 a;overflow:hidden",
    "negative_indent": "text-indent:-2em;overflow:hidden",
    "indent_calc": "text-indent:calc(1em - 3em);overflow:hidden",
    "sr_only": (
        "position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;"
        "clip:rect(0,0,0,0);white-space:nowrap;border:0"
    ),
    "sr_only_without_clip": "position:absolute;width:1px;height:1px;margin:-1px;overflow:hidden",
    "clip_rect": "position:absolute;clip:rect(0 0 0 0)",
    "clip_path_circle": "clip-path:circle(0)",
    "clip_path_inset": "clip-path:inset(100%)",
    "clip_path_polygon": "clip-path:polygon(0 0,0 0,0 0)",
    "text_fill_transparent": "-webkit-text-fill-color:transparent",
    **{
        f"short_box_{unit}": f"height:.3{unit};overflow:hidden"
        for unit in ("ex", "ch", "cap", "ic", "rex", "rch", "rcap", "ric", "rem")
    },
    "thin_column_ch": "width:.1ch;overflow:hidden",
    "one_ex_box": "height:1ex;overflow:hidden",
    "part_of_a_line": "height:.9lh;overflow:hidden",
    "root_lines": "max-height:4rlh;overflow:hidden",
    "viewport_box": "height:40vh;overflow:hidden",
    "small_viewport_box": "max-width:1svw;overflow:hidden",
    "container_box": "width:50cqw;overflow:hidden",
}
CLIPPED_KEPT = {
    "tall_box": "height:20px;overflow:hidden",
    "capped_box": "max-height:40px;overflow:hidden",
    "line_height_zero_unclipped": "line-height:0",
    "line_height_clipped": "line-height:1.4;overflow:hidden",
    "line_height_px_clipped": "line-height:20px;overflow:hidden",
    "indent_unclipped": "text-indent:-2em",
    "positive_indent_clipped": "text-indent:2em;overflow:hidden",
    "small_margin": "margin:-1px",
    "absolute": "position:absolute",
    "clip_path_none": "clip-path:none",
    "clip_auto": "clip:auto",
    **{
        f"tall_box_{unit}": f"height:3{unit};overflow:hidden"
        for unit in ("ex", "ch", "cap", "ic", "rex", "rch", "rcap", "ric", "rem", "em")
    },
    "one_line": "max-height:1lh;overflow:hidden",
    "percent_box": "width:100%;overflow:hidden",
    "viewport_unclipped": "height:1vh",
}


@pytest.mark.parametrize("name", sorted(CLIPPED_HIDDEN))
def test_text_clipped_away_is_hidden(name: str) -> None:
    css = CLIPPED_HIDDEN[name]
    assert not _shown(f'<div style="{css}">{{c}}</div>')
    assert not _shown(f"<style>.k{{{css}}}</style><div class=k>{{c}}</div>")


@pytest.mark.parametrize("name", sorted(CLIPPED_KEPT))
def test_text_a_box_does_not_clip_away_is_kept(name: str) -> None:
    css = CLIPPED_KEPT[name]
    assert _shown(f'<div style="{css}">{{c}}</div>')
    assert _shown(f"<style>.k{{{css}}}</style><div class=k>{{c}}</div>")


@pytest.mark.parametrize("css", ["line-height:0", "text-indent:-50px"])
def test_a_tight_line_or_indent_is_inherited_and_clipped_by_any_box_above(css: str) -> None:
    assert not _shown(f'<div style="overflow:hidden"><p style="{css}">{{c}}</p></div>')
    assert not _shown(f'<div style="{css};overflow:hidden"><p>{{c}}</p></div>')
    reset = "line-height:1.5" if "line" in css else "text-indent:0"
    assert _shown(f'<div style="{css};overflow:hidden"><p style="{reset}">{{c}}</p></div>')
    assert _shown(f'<div style="{css}"><p>{{c}}</p></div>')


def test_a_tight_line_keeps_the_image_and_the_link_it_wraps() -> None:
    html = (
        '<div style="line-height:0;overflow:hidden"><a href="https://example.com/x">'
        '<img src="https://example.com/x.png" alt="{c}"></a></div>'
    )
    text = _text(html.replace("{c}", CANARY))
    assert CANARY in text and "https://example.com/x" in text


@pytest.mark.parametrize("css", ["letter-spacing:-1em", "line-height:0;overflow:hidden"])
@pytest.mark.parametrize("inner", ["{c}", " <b>{c}</b> ", "<br>{c}<br>"])
def test_a_link_whose_text_cannot_be_read_loses_its_address(css: str, inner: str) -> None:
    html = f'<div style="{css}"><a href="https://example.com/x">{inner}</a></div>'
    text = _text(html.replace("{c}", CANARY))
    assert CANARY not in text and "example.com" not in text


def test_spacing_that_cannot_be_read_still_parts_the_words_around_it() -> None:
    reset = '<span style="letter-spacing:normal">{}</span>'
    html = (
        f'<div style="letter-spacing:-.31em">{reset.format("left")} {reset.format("right")}</div>'
    )
    assert "left right" in _text(html)


SPACING_HIDDEN = {
    "overlapping_letters": "letter-spacing:-1em",
    "overlapping_px": "letter-spacing:-4px",
    "letters_far_apart": "letter-spacing:1000px",
    "letters_two_em": "letter-spacing:2em",
    "letters_bare_number": "letter-spacing:1000",
    "letters_bare_negative": "letter-spacing:-5",
    "words_bare_number": "word-spacing:1000",
    "words_bare_negative": "word-spacing:-30",
    "letters_bare_dropped_then_valid": "letter-spacing:-1em;letter-spacing:1",
    "words_bare_dropped_then_valid": "word-spacing:3em;word-spacing:2",
    "letters_percent": "letter-spacing:-30%",
    "letters_viewport": "letter-spacing:5vw",
    "letters_calc": "letter-spacing:calc(1px * 1000)",
    "letters_variable": "letter-spacing:var(--s)",
    "letters_ch": "letter-spacing:-.3ch",
    "words_far_apart": "word-spacing:1000px",
    "words_overlapping": "word-spacing:-1em",
    "words_three_em": "word-spacing:3em",
    "words_calc": "word-spacing:calc(100vw)",
}
SPACING_KEPT = {
    "letters_normal": "letter-spacing:normal",
    "letters_zero": "letter-spacing:0",
    "letters_tight_heading": "letter-spacing:-1px",
    "letters_tight_em": "letter-spacing:-0.02em",
    "letters_tightest": "letter-spacing:-3px",
    "letters_caps": "letter-spacing:.2em",
    "letters_wide": "letter-spacing:16px",
    "letters_percent": "letter-spacing:10%",
    "letters_unknown_word": "letter-spacing:wide",
    "letters_bare_one": "letter-spacing:1",
    "words_bare_two": "word-spacing:2",
    "words_wide": "word-spacing:2px",
    "words_inline_block_gap": "word-spacing:-4px",
    "words_em": "word-spacing:.5em",
    "words_initial": "word-spacing:initial",
}


@pytest.mark.parametrize("name", sorted(SPACING_HIDDEN))
def test_spacing_that_overlaps_or_scatters_glyphs_hides_the_text(name: str) -> None:
    css = SPACING_HIDDEN[name]
    assert not _shown(f'<p style="{css}">{{c}}</p>')
    if "var(" not in css:
        assert not _shown(f"<style>.k{{{css}}}</style><p class=k>{{c}}</p>")
        assert not _shown(f'<div style="{css}"><p style="font-size:14px">{{c}}</p></div>')


@pytest.mark.parametrize("name", sorted(SPACING_KEPT))
def test_ordinary_spacing_keeps_the_text(name: str) -> None:
    css = SPACING_KEPT[name]
    assert _shown(f'<p style="{css}">{{c}}</p>')
    assert _shown(f"<style>.k{{{css}}}</style><p class=k>{{c}}</p>")


@pytest.mark.parametrize("prop", ["letter-spacing", "word-spacing"])
def test_spacing_is_inherited_until_a_child_resets_it(prop: str) -> None:
    outer = f'<div style="{prop}:-2em">{{}}</div>'
    assert _shown(outer.format(f'<p style="{prop}:normal">{{c}}</p>'))
    assert _shown(outer.format(f'<p style="{prop}:initial">{{c}}</p>'))
    for kept in ("inherit", "unset", "revert", "wobble"):
        assert not _shown(outer.format(f'<p style="{prop}:{kept}">{{c}}</p>')), kept


@pytest.mark.parametrize(
    ("prop", "parent", "child"), [("letter-spacing", "-1em", "1"), ("word-spacing", "3em", "2")]
)
def test_a_unitless_spacing_never_clears_a_scattering_parent(
    prop: str, parent: str, child: str
) -> None:
    # standards mode drops the declaration, quirks mode reads pixels: neither may show the text
    assert not _shown(f'<div style="{prop}:{parent}"><p style="{prop}:{child}">{{c}}</p></div>')
    assert _shown(f'<div style="{prop}:{parent}"><p style="{prop}:normal">{{c}}</p></div>')


SPACING_THEN_KEYWORD = [
    ("letter-spacing:-1em;letter-spacing:inherit", False),
    ("letter-spacing:-1em;letter-spacing:unset", False),
    ("letter-spacing:-1em;letter-spacing:revert", False),
    ("letter-spacing:-1em;letter-spacing:revert-layer", False),
    ("word-spacing:3em;word-spacing:inherit", False),
    ("word-spacing:3em;word-spacing:revert-layer", False),
    ("word-spacing:3em;word-spacing:unset", False),
    ("word-spacing:3em;word-spacing:revert", False),
    ("letter-spacing:1000;letter-spacing:inherit", False),
    ("letter-spacing:1000;letter-spacing:unset", False),
    ("word-spacing:1000;word-spacing:revert", False),
    ("letter-spacing:-1em !important;letter-spacing:inherit", False),
    ("letter-spacing:-1em;letter-spacing:inherit;letter-spacing:revert-layer", False),
    ("letter-spacing:-1em;letter-spacing:initial", True),
    ("letter-spacing:-1em;letter-spacing:normal", True),
    ("word-spacing:3em;word-spacing:initial", True),
]


@pytest.mark.parametrize(("css", "shown"), SPACING_THEN_KEYWORD)
def test_a_later_css_wide_keyword_only_clears_an_earlier_spacing_with_initial(
    css: str, shown: bool
) -> None:
    assert _shown(f'<p style="{css}">{{c}}</p>') is shown
    assert _shown(f"<style>.k{{{css}}}</style><p class=k>{{c}}</p>") is shown


def _nested(styles: list[str], inner: str = "{c}") -> str:
    html = inner
    for style in reversed(styles):
        html = f'<div style="{style}">{html}</div>'
    return html


# Spacing within the pixel range is still judged in ems against the font size it applies to.
SPACING_AT_SIZE_HIDDEN = {
    "px_half_an_em": '<p style="font-size:6px;letter-spacing:-3px">{c}</p>',
    "px_on_smaller_text": '<p style="font-size:5px;letter-spacing:-3px">{c}</p>',
    "px_words_on_small_text": '<p style="font-size:6px;word-spacing:-8px">{c} x</p>',
    "px_wide_on_small_text": '<p style="font-size:8px;letter-spacing:12px">{c}</p>',
    "px_inherited_into_small_text": _nested(["letter-spacing:-3px", "font-size:6px"]),
    "px_from_a_sheet": "<style>.k{letter-spacing:-3px}</style>"
    '<p class=k style="font-size:6px">{c}</p>',
    "em_inherited_as_pixels": _nested(["font-size:100px;letter-spacing:-.19em", "font-size:10px"]),
    "words_em_inherited": _nested(["font-size:64px;word-spacing:-.4em", "font-size:8px"]),
    "em_after_a_shrink": _nested(["font-size:6px", "letter-spacing:-2px"]),
    "rem_on_small_text": '<p style="font-size:6px;letter-spacing:-.18rem">{c}</p>',
    "rem_wide_on_small_text": '<p style="font-size:6px;letter-spacing:1rem">{c}</p>',
    "rex_on_small_text": '<p style="font-size:6px;letter-spacing:-.18rex">{c}</p>',
    "rch_on_small_text": '<p style="font-size:6px;letter-spacing:-.18rch">{c}</p>',
    "rcap_on_small_text": '<p style="font-size:6px;letter-spacing:-.18rcap">{c}</p>',
    "ric_wide_on_small_text": '<p style="font-size:6px;letter-spacing:1ric">{c}</p>',
    "rem_words_on_small_text": '<p style="font-size:6px;word-spacing:-.25rem">{c} x</p>',
    "rem_words_wide": '<p style="font-size:6px;word-spacing:1rem">{c} x</p>',
    "rem_of_a_large_root": '<html style="font-size:40px"><body>'
    '<p style="font-size:10px;letter-spacing:.5rem">{c}</p></body></html>',
    "rem_of_a_root_sheet": "<style>:root{font-size:40px}</style>"
    '<p style="font-size:10px;letter-spacing:.5rem">{c}</p>',
    "rem_inherited_into_small_text": _nested(
        ["font-size:10px;letter-spacing:.5rem", "font-size:6px"]
    ),
    "rem_of_an_unknown_root": '<html style="font-size:2vw"><body>'
    '<p style="font-size:10px;letter-spacing:.05rem">{c}</p></body></html>',
    "em_of_an_unknown_size": _nested(["font-size:4vw;letter-spacing:.05em", "font-size:10px"]),
    "words_em_of_an_unknown_size": _nested(["font-size:4vw;word-spacing:.1em", "font-size:10px"]),
    "px_under_a_floor_size": _nested(
        ["font-size:100px;letter-spacing:.5em", "font-size:max(14px,.001vw)"]
    ),
    "words_under_a_floor_size": _nested(
        ["font-size:100px;word-spacing:3em", "font-size:max(14px,.001vw)"]
    ),
}
SPACING_AT_SIZE_KEPT = {
    "px_on_large_text": '<h1 style="font-size:32px;letter-spacing:-3px">{c}</h1>',
    "px_tracking_on_small_caps": '<p style="font-size:11px;letter-spacing:2px">{c}</p>',
    "em_on_large_text": '<h1 style="font-size:64px;letter-spacing:-.05em">{c}</h1>',
    "em_inherited_into_larger_text": _nested(["letter-spacing:-.19em", "font-size:20px"]),
    "reset_in_small_text": _nested(["letter-spacing:-3px", "font-size:6px;letter-spacing:0"]),
    "px_under_unknown_size": _nested(["font-size:4vw", "letter-spacing:-1px"]),
    "rem_on_large_text": '<h1 style="font-size:32px;letter-spacing:-.1rem">{c}</h1>',
    "rem_at_the_root_size": '<p style="letter-spacing:.1rem">{c}</p>',
    "rem_of_a_small_root": '<html style="font-size:10px"><body>'
    '<p style="font-size:10px;letter-spacing:.5rem">{c}</p></body></html>',
    "rem_of_a_small_root_sheet": "<style>:root{font-size:10px}</style>"
    '<p style="font-size:10px;letter-spacing:.5rem">{c}</p>',
    "rem_on_the_root_itself": '<html style="font-size:30px;letter-spacing:.5rem"><body>'
    "<p>{c}</p></body></html>",
    "ric_on_large_text": '<h1 style="font-size:32px;letter-spacing:.5ric">{c}</h1>',
    "rem_words_on_large_text": '<p style="font-size:24px;word-spacing:1rem">{c} x</p>',
    "em_of_an_unknown_size_kept_relative": _nested(
        ["font-size:4vw;letter-spacing:.05em", "font-size:1.2em"]
    ),
    "px_of_an_unknown_root": '<html style="font-size:2vw"><body>'
    '<p style="font-size:10px;letter-spacing:.5px">{c}</p></body></html>',
}


@pytest.mark.parametrize("name", sorted(SPACING_AT_SIZE_HIDDEN))
def test_spacing_out_of_range_at_the_font_size_hides_the_text(name: str) -> None:
    assert not _shown(SPACING_AT_SIZE_HIDDEN[name])


@pytest.mark.parametrize("name", sorted(SPACING_AT_SIZE_KEPT))
def test_spacing_in_range_at_the_font_size_keeps_the_text(name: str) -> None:
    assert _shown(SPACING_AT_SIZE_KEPT[name])


BLURS_HIDDEN = {
    "two_nested": _nested(["filter:blur(.6px)", "filter:blur(.6px)"]),
    "four_nested": _nested(["filter:blur(1px)"] * 4),
    "many_nested": _nested(["filter:blur(1px)"] * 30),
    "em_nested": _nested(["filter:blur(.06em)"] * 30),
    "prefixed_nested": _nested(["-webkit-filter:blur(1px)", "filter:blur(1px)"]),
    "with_opacity": _nested(["filter:opacity(.9) blur(.75pt)", "filter:blur(1px)"]),
    "inherit": _nested(["filter:blur(.6px)", "filter:inherit"]),
    "all_inherit": _nested(["filter:blur(.6px)", "all:inherit"]),
    "sheet_and_inline": "<style>.k{filter:blur(1px)}</style>"
    '<div class=k><p style="filter:blur(1px)">{c}</p></div>',
    "svg_groups": '<svg><g filter="blur(1px)"><text filter="blur(1px)">{c}</text></g></svg>',
}
BLURS_KEPT = {
    "one": _nested(["filter:blur(1px)"]),
    "two_halves": _nested(["filter:blur(.5px)", "filter:blur(.5px)"]),
    "siblings": '<div style="filter:blur(1px)">{c}</div><div style="filter:blur(1px)">x</div>',
    "reset_inherit_chain": _nested(["filter:blur(.6px)", "filter:none"]),
    "shadow_blur": _nested(["filter:drop-shadow(0 0 3px #000)"] * 4),
}


@pytest.mark.parametrize("name", sorted(BLURS_HIDDEN))
def test_nested_blurs_that_add_up_past_a_pixel_hide_the_text(name: str) -> None:
    assert not _shown(BLURS_HIDDEN[name])


@pytest.mark.parametrize("name", sorted(BLURS_KEPT))
def test_blurs_that_add_up_to_a_pixel_at_most_keep_the_text(name: str) -> None:
    assert _shown(BLURS_KEPT[name])


COMPOUNDED_HIDDEN = {
    "clamp_math_shrinks": _nested(["font-size:clamp(8px,calc(1vw + 8px),9px)", "font-size:.1em"]),
    "body_min_viewport_hides_descendants": (
        '<body style="font-size:min(5vw,24px)"><p>{c}</p></body>'
    ),
    "root_min_viewport_hides_descendants": (
        '<html style="font-size:min(5vw,24px)"><body><p>{c}</p></body></html>'
    ),
    "clamp_rex_minus_chain": (
        '<html style="font-size:4vw"><body><div style="font-size:clamp(8px,1rex - 500px,1000px)">'
        '<div style="font-size:.3em"><p style="font-size:.35em">{c}</p></div></div></body></html>'
    ),
    "clamp_rex_then_em_minus": (
        '<html style="font-size:4vw"><body><div style="font-size:clamp(8px,1rex,1000px)">'
        '<p style="font-size:min(20px,1em - 500px)">{c}</p></div></body></html>'
    ),
    "clamp_root_spacing": (
        '<html style="font-size:clamp(8px,100vw,100vw)"><body>'
        '<p style="font-size:14px;letter-spacing:.1rem">{c}</p></body></html>'
    ),
    "clamp_root_spacing_words": (
        '<html style="font-size:clamp(8px,100vw,100vw)"><body>'
        '<p style="font-size:14px;word-spacing:1.9rem">{c} x</p></body></html>'
    ),
    "clamp_root_spacing_sheet": (
        "<style>html{font-size:clamp(8px,100vw,100vw)}</style>"
        '<p style="font-size:14px;letter-spacing:.1rem">{c}</p>'
    ),
    "clamp_root_rem_child": (
        '<html style="font-size:clamp(8px,100vw,100vw)">'
        '<body><div style="font-size:1rem;letter-spacing:.1em">'
        '<p style="font-size:14px">{c}</p></div></body></html>'
    ),
    "clamp_root_rem_math": (
        '<html style="font-size:clamp(8px,4vw,40px)"><body>'
        '<p style="font-size:calc(40px - 1rem)">{c}</p></body></html>'
    ),
    "scale_properties": '<p style="transform:scale(.8);scale:.8;zoom:.7">{c}</p>',
    "scale_ancestors": _nested(["transform:scale(.6)", "transform:scale(.6)"]),
    "zoom_ancestors": _nested(["zoom:.6", "zoom:.6"]),
    "scale_property_ancestors": _nested(["scale:.6", "scale:.6 1"]),
    "mixed_ancestors": _nested(["transform:scale(.7)", "zoom:.7"]),
    "one_axis_ancestors": _nested(["transform:scalex(.6)", "transform:scale(1, .6)"]),
    "prefixed_ancestors": _nested(["-webkit-transform:scale(.6)", "-webkit-transform:scale(.6)"]),
    "rotated_and_scaled": _nested(["transform:rotate(10deg) scale(.6)", "transform:scale(.6)"]),
    "svg_groups": (
        '<svg><g transform="scale(.6)"><g transform="scale(.6)"><text>{c}</text></g></g></svg>'
    ),
    "sheet_and_inline": "<style>.k{transform:scale(.6)}</style>"
    '<div class=k><p style="transform:scale(.6)">{c}</p></div>',
    "size_times_scale": '<p style="font-size:2px;transform:scale(.6)">{c}</p>',
    "size_times_ancestor_zoom": _nested(["zoom:.5", "font-size:2.6px"]),
    "em_times_scale": _nested(["font-size:.12em", "transform:scale(.6)"]),
    "em_chain": _nested(["font-size:.3em", "font-size:.3em", "font-size:.3em"]),
    "percent_chain": _nested(["font-size:50%"] * 4),
    "smaller_chain": _nested(["font-size:smaller"] * 14),
    "small_elements": "<small>" * 14 + "{c}" + "</small>" * 14,
    "sub_and_h6": "<h6>" + "<sub>" * 12 + "{c}" + "</sub>" * 12 + "</h6>",
    "root_rem": '<html style="font-size:2px"><p style="font-size:.6rem">{c}</p></html>',
    "legacy_font_size": '<font size="1"><span style="font-size:.12em">{c}</span></font>',
    "relative_legacy_size": '<font size="-5"><span style="font-size:.12em">{c}</span></font>',
    "bare_number_caps_size": _nested(["font-size:1", "font-size:.9em"]),
    "unknown_size_then_em": _nested(["font-size:4vw", "font-size:.3em", "font-size:.3em"]),
    "font_shorthand_chain": _nested(["font:.3em a", "font:.3em/1 a", "font:italic .3em a"]),
    "transform_inherit": _nested(["transform:scale(.6)", "transform:inherit"]),
    "none_does_not_undo": "<style>.b{transform:scale(1.6)}</style>"
    + _nested(["transform:none", "transform:scale(.6)", "transform:scale(.6)"]).replace(
        "<div ", "<div class=b ", 1
    ),
    "important_sheet_scale": "<style>.k{transform:scale(.6)!important}</style>"
    '<div class=k style="transform:scale(1.5)"><p style="transform:scale(.6)">{c}</p></div>',
    "all_inherit_opacity": _nested(["opacity:.2", "all:inherit"]),
    "all_inherit_filter": _nested(["filter:opacity(.2)", "all:inherit"]),
    "all_inherit_scale": _nested(["transform:scale(.6)", "all:inherit"]),
    "all_inherit_zoom": _nested(["zoom:.6", "all:inherit"]),
    "all_inherit_scale_property": _nested(["scale:.6", "all:inherit"]),
    "all_inherit_chain": _nested(
        ["transform:scale(.8)", "all:inherit", "all:inherit", "all:inherit"]
    ),
    "relative_min_chain": _nested(["font-size:min(.5em,100px)"] * 4),
    "relative_clamp_chain": _nested(["font-size:clamp(0px,.5em,100px)"] * 4),
    "percent_min_chain": _nested(["font-size:min(50%,100px)"] * 4),
    "font_shorthand_min_chain": _nested(["font:min(.5em,100px) a"] * 4),
    "relative_math_after_unknown_size": _nested(["font-size:4vw", "font-size:min(.5em,9px)"]),
    "enlarged_above_a_viewport_size": _nested(
        ["font-size:4vw", "font-size:10em", "font-size:1vw", "font-size:.5em", "font-size:.15em"]
    ),
    "percent_above_a_container_size": _nested(
        ["font-size:4vw", "font-size:300%", "font-size:1cqw", "font-size:.3em", "font-size:.3em"]
    ),
    "enlarged_then_absolute_then_viewport": _nested(
        [
            "font-size:4vw",
            "font-size:10em",
            "font-size:calc(100px)",
            "font-size:1vw",
            "font-size:.2em",
            "font-size:.2em",
        ]
    ),
    "container_unit_after_shrink": _nested(
        ["font-size:.3em", "font-size:.3em", "font-size:1cqw", "font-size:.3em"]
    ),
    "container_unit_under_shrunk_parent": _nested(
        ["font-size:.3em", "font-size:.3em", "font-size:1cqw"]
    ),
    "container_unit_first_then_shrink": _nested(["font-size:1cqw"] + ["font-size:.3em"] * 3),
    "viewport_unit_after_shrink": _nested(
        ["font-size:.3em", "font-size:.3em", "font-size:4vw", "font-size:.3em"]
    ),
    "container_units_between_shrinks": _nested(
        ["font-size:.3em", "font-size:1cqw", "font-size:.3em", "font-size:1cqh", "font-size:.3em"]
    ),
    "container_unit_shorthand_after_shrink": _nested(
        ["font-size:.3em", "font-size:.3em", "font:1cqw a", "font-size:.3em"]
    ),
    "percent_shrink_then_container": _nested(
        ["font-size:30%", "font-size:30%", "font-size:1.2cqw", "font-size:30%"]
    ),
    # a browser drops a mistyped max() and keeps the inherited size, so it never resets a chain
    "mistyped_max_after_shrink": _nested(
        ["font-size:.3em", "font-size:.3em", "font-size:max(14px*1px,1vw)", "font-size:.3em"]
    ),
    "bare_number_max_after_shrink": _nested(
        ["font-size:.3em", "font-size:.3em", "font-size:max(14,1vw)", "font-size:.3em"]
    ),
    "max_viewport_after_shrink": _nested(
        ["font-size:.3em", "font-size:.3em", "font-size:max(14px,1vw)", "font-size:.3em"]
    ),
    "floor_chain": _nested(["font-size:max(2px,.001vw)", "font-size:.5em", "font-size:.5em"]),
    "clamp_floor_chain": _nested(
        ["font-size:clamp(2px,.001vw,100px)", "font-size:.5em", "font-size:.5em"]
    ),
    "floor_under_known_small_parent": _nested(
        ["font-size:.3em", "font-size:max(14px,.001vw)", "font-size:.05em"]
    ),
    "container_unit_under_small_known_parent": _nested(
        ["font-size:.3em", "font-size:.3em", "font-size:1cqw", "font-size:.5em", "font-size:.5em"]
    ),
    "min_viewport_under_shrunk_parent": _nested(
        ["font-size:.3em", "font-size:.3em", "font-size:min(100px,.1vw)"]
    ),
    # an enlarging transform has no effect on an inline box, so it never offsets a shrink
    "grown_then_shrunk": _nested(["transform:scale(2)", "transform:scale(.6)", "zoom:.6"]),
    "inline_transform_grows": '<p><span style="transform:scale(2)"><span style="zoom:.6">'
    '<span style="zoom:.6">{c}</span></span></span></p>',
    "inline_scale_grows": '<p><b style="scale:2"><b style="zoom:.6"><b style="zoom:.6">{c}'
    "</b></b></b></p>",
    "inline_transform_under_em_chain": '<p><a style="transform:scale(3)">'
    + _nested(["font-size:.5em"] * 4).replace("div", "span")
    + "</a></p>",
}
COMPOUNDED_KEPT = {
    "scale_one": '<p style="transform:scale(1);scale:1;zoom:1">{c}</p>',
    "slight": _nested(["transform:scale(.9)", "transform:scale(.95)"]),
    "hover_grow": '<a href="https://example.com/" style="transform:scale(1.05)">{c}</a>',
    "counter_scaled": _nested(["transform:scale(.6)", "transform:scale(1.5)"]),
    "relative_min_twice": _nested(["font-size:min(.5em,100px)"] * 2),
    "clamped_relative_chain": _nested(["font-size:clamp(12px,1em,18px)"] * 4),
    "root_relative_min_chain": _nested(["font-size:min(.5rem,100px)"] * 4),
    "zoom_grown_then_shrunk": _nested(["zoom:2", "transform:scale(.6)", "zoom:.6"]),
    "inline_zoom_grows": '<p><span style="zoom:2"><span style="zoom:.6">'
    '<span style="zoom:.6">{c}</span></span></span></p>',
    "inline_transform_alone": '<p><span style="transform:scale(2)">{c}</span></p>',
    "zoom_normal": _nested(["zoom:normal", "zoom:.8"]),
    "nested_ninety": _nested(["font-size:.9em"] * 4),
    "small_once": "<p><small>{c}</small></p>",
    "subscript": "<p>H<sub>{c}</sub></p>",
    "h6": "<h6>{c}</h6>",
    "legacy_font": '<font size="1">{c}</font>',
    "reset_after_zero": _nested(["font-size:0;line-height:0", "font-size:14px;line-height:20px"]),
    "absolute_resets_chain": _nested(["font-size:.3em", "font-size:.3em", "font-size:14px"]),
    "unknown_size": _nested(["font-size:4vw", "font-size:.8em"]),
    "container_unit": _nested(["font-size:1.2cqw", "font-size:.8em"]),
    "enlarged_above_a_viewport_size_kept": _nested(
        ["font-size:4vw", "font-size:10em", "font-size:1vw", "font-size:.8em"]
    ),
    "container_unit_under_ordinary_size": _nested(
        ["font-size:12px", "font-size:1.2cqw", "font-size:.8em"]
    ),
    "viewport_unit_under_nested_ninety": _nested(["font-size:.9em"] * 3 + ["font-size:4vw"]),
    "keyword_size": _nested(["font-size:.3em", "font-size:small"]),
    "all_unset": _nested(["opacity:.6;transform:scale(.6)", "all:unset"]),
    "all_initial": _nested(["zoom:.6", "all:initial"]),
    "svg_text": '<svg><g transform="scale(.8)"><text>{c}</text></g></svg>',
}


@pytest.mark.parametrize("name", sorted(COMPOUNDED_HIDDEN))
def test_sizes_and_scales_that_multiply_below_the_floor_hide_the_text(name: str) -> None:
    assert not _shown(COMPOUNDED_HIDDEN[name])


@pytest.mark.parametrize("name", sorted(COMPOUNDED_KEPT))
def test_sizes_and_scales_that_stay_readable_keep_the_text(name: str) -> None:
    assert _shown(COMPOUNDED_KEPT[name])


UNITLESS_SPACING = [
    ("letter-spacing", "-4px"),
    ("letter-spacing", "-1em"),
    ("word-spacing", "3em"),
    ("word-spacing", "1000px"),
]


@pytest.mark.parametrize(("prop", "parent"), UNITLESS_SPACING)
@pytest.mark.parametrize(
    ("child", "shown"),
    [
        ("{p}:1", False),
        ("{p}:-1", False),
        ("{p}:1000", False),
        ("{p}:+1", False),
        ("{p}:1e1", False),
        ("{p}:normal;{p}:1", False),
        ("{p}:1;{p}:normal", True),
        ("{p}:1 !important;{p}:normal", False),
        ("{p}:0", True),
        ("{p}:normal", True),
    ],
)
def test_a_unitless_spacing_never_clears_a_scattering_parent_under_either_reading(
    prop: str, parent: str, child: str, shown: bool
) -> None:
    # standards mode drops a unitless non-zero length and keeps the parent's, quirks mode reads it
    # as pixels: the text is hidden unless both readings leave it readable
    inner = child.format(p=prop)
    assert _shown(
        f'<div style="{prop}:{parent};font-size:6px"><p style="{inner}">{{c}}</p></div>'
    ) is (shown)
    sheet = (
        f'<style>p{{{inner}}}</style><div style="{prop}:{parent};font-size:6px"><p>{{c}}</p></div>'
    )
    assert _shown(sheet) is shown


CONTAINER_UNITS = ["cqw", "cqh", "cqi", "cqb", "cqmin", "cqmax"]


@pytest.mark.parametrize("unit", CONTAINER_UNITS)
@pytest.mark.parametrize(
    "styles",
    [
        [".3em", ".3em", "1U", ".3em"],
        [".3em", ".3em", "1U"],
        ["1U", ".3em", ".3em", ".3em"],
        [".3em", "1U", ".3em", "1U", ".3em"],
        [".3em", ".3em", "calc(1U)", ".3em"],
        [".3em", ".3em", "min(100px,1U)", ".3em"],
        [".3em", ".3em", "max(1U,5px)", ".3em"],
    ],
)
def test_a_container_unit_never_resets_the_shrink_above_it(unit: str, styles: list[str]) -> None:
    sizes = [f"font-size:{size.replace('U', unit)}" for size in styles]
    assert not _shown(_nested(sizes))
    assert not _shown(_nested([*sizes[:-1], sizes[-1].replace("font-size:", "font:") + " a"]))
    assert _shown(_nested([*sizes, "font-size:14px"]))


LINE_UNITS = ["lh", "rlh"]


@pytest.mark.parametrize("unit", LINE_UNITS)
@pytest.mark.parametrize("value", ["1", ".5", "2", "20"])
def test_a_line_unit_size_reads_a_line_height_that_is_set_freely(unit: str, value: str) -> None:
    tight = '<div style="line-height:.01"><p style="line-height:normal;{}">{{c}}</p></div>'
    assert not _shown(tight.format(f"font-size:{value}{unit}"))
    assert not _shown(tight.format(f"font:{value}{unit} a"))
    assert not _shown(_nested(["font-size:.3em", "font-size:.3em", f"font-size:{value}{unit}"]))
    assert _shown(
        _nested(["font-size:.3em", "font-size:.3em", f"font-size:{value}{unit}", "font-size:14px"])
    )


# a browser rejects a size that is not a length and keeps the inherited or an earlier one
MISTYPED_SIZES = [
    "calc(3)",
    "calc(2 * 3)",
    "calc((3))",
    "calc(3 + 2)",
    "calc(10px / 2px)",
    "calc(10px / 10px * 20)",
    "min(3, 2)",
    "max(12, 14)",
    "clamp(1, 12, 20)",
    "calc(pi)",
    "calc(10px * 10px)",
    "calc(10px / 1px)",
    "calc(2 / 1px * 10px)",
    "calc(10px + 2)",
    "calc(2 + 10px)",
    "calc(10px - 0)",
    "calc(50% + 2)",
    "calc(10% * 2%)",
    "calc(10px * (2px / 1px))",
    "min(10px, 2)",
    "max(2, 10px)",
    "clamp(1px, 10px, 2)",
    "calc(1em * 1em)",
]


@pytest.mark.parametrize("value", MISTYPED_SIZES)
def test_a_size_that_is_not_a_length_never_clears_a_smaller_one(value: str) -> None:
    assert not _shown(f'<p style="font-size:2px;font-size:{value}">{{c}}</p>')
    assert not _shown(f'<p style="font:2px a;font:{value} a">{{c}}</p>')
    assert not _shown(_nested(["font-size:.3em"] * 3 + [f"font-size:{value}"]))
    assert not _shown(_nested(["font-size:.3em"] * 3 + [f"font:{value} a"]))


@pytest.mark.parametrize(
    "value", ["calc(2 * 10px)", "calc(10px / 2)", "calc(1px * 12)", "min(12px, 20px)"]
)
def test_a_typed_size_is_still_read(value: str) -> None:
    assert _shown(f'<p style="font-size:2px;font-size:{value}">{{c}}</p>')


HOSTILE_NUMBERS = [
    "font-size:1e-999999999em",
    "font-size:1e999999999px",
    "font-size:." + "9" * 5000 + "em",
    "font-size:" + "1" * 5000 + "px",
    "letter-spacing:" + "1" * 5000 + "px",
    "line-height:." + "0" * 5000 + "1;overflow:hidden",
    "transform:scale(." + "9" * 5000 + ")",
    "zoom:1e-999999999",
]


@pytest.mark.parametrize("css", HOSTILE_NUMBERS)
def test_a_hostile_number_is_read_without_failing_the_part(css: str) -> None:
    with cpu_budget(1):
        result = html_to_text(_nested([css, "font-size:.9em"]).replace("{c}", CANARY))
    assert NOTE_HIDDEN in result.notes or CANARY in result.text
    assert all("fail" not in note for note in result.notes)


def test_a_huge_size_is_settled_below_and_still_shrinks_to_nothing() -> None:
    assert not _shown(_nested(["font-size:1e300px", "font-size:1e300em", "font-size:1e-300em"]))
    assert not _shown(_nested(["font-size:1e300px", "font-size:1e-300em", "font-size:.5em"]))


IGNORED_VALUES = {
    "letter-spacing:-2em": ["2", "1.px", "0foo", "2.px"],
    "word-spacing:-2em": ["2", "1.px", "0foo"],
    "text-indent:-2em;overflow:hidden": ["2", "1.px", "0foo"],
    "line-height:0;overflow:hidden": ["20.px", "20foo"],
}


@pytest.mark.parametrize("parent", sorted(IGNORED_VALUES))
def test_a_value_a_browser_ignores_never_clears_what_the_parent_hides(parent: str) -> None:
    prop = parent.split(":")[0]
    for value in IGNORED_VALUES[parent]:
        assert not _shown(_nested([parent, f"{prop}:{value}"])), value


@pytest.mark.parametrize("value", ["20.px", "5foo", "20pxx", "1e1", "min(.3em, 20px)"])
def test_a_size_a_browser_ignores_or_caps_never_resets_a_shrinking_chain(value: str) -> None:
    assert not _shown(_nested(["font-size:.3em"] * 3 + [f"font-size:{value}"]))


@pytest.mark.parametrize("css", ["font-size:revert", "all:revert", "font:revert"])
def test_revert_gives_an_element_the_agent_size_again(css: str) -> None:
    assert not _shown(f'<small style="{css}">' * 14 + "{c}" + "</small>" * 14)
    assert _shown('<small style="font-size:inherit">' * 14 + "{c}" + "</small>" * 14)


def test_ruby_text_is_half_its_base() -> None:
    assert not _shown("<ruby>" + "<rt>" * 4 + "{c}" + "</rt>" * 4 + "</ruby>")
    assert _shown("<ruby>base<rt>{c}</rt></ruby>")


def test_a_known_size_is_judged_by_its_pixels_not_by_how_far_it_shrank() -> None:
    assert _shown(_nested(["font-size:100px", "font-size:.3em", "font-size:.3em"]))


def test_a_link_on_an_image_without_alt_keeps_its_address_under_a_tight_line() -> None:
    html = (
        '<div style="line-height:0;overflow:hidden"><a href="https://example.com/x">'
        '<img src="https://example.com/x.png"></a></div>'
    )
    assert "https://example.com/x" in _text(html)


BELOW_HALF_BLACK = ["", "background:#fff", "background:url(x.png)", "background:#fff url(x.png)"]


@pytest.mark.parametrize("below", BELOW_HALF_BLACK)
def test_mid_grey_on_half_black_is_hidden_wherever_it_rounds_and_black_kept(below: str) -> None:
    html = '<div style="{}"><b style="background:rgba(0,0,0,.5);color:{}">{{c}}</b></div>'
    for grey in ("#808080", "#7f7f7f"):
        assert not _shown(html.format(below, grey)), grey
    assert _shown(html.format(below, "#000"))


_HUGE = "1" * 4301


@pytest.mark.parametrize(
    "size",
    [
        f"clamp(14.{_HUGE}px,2vw,20px)",
        f"clamp(14px,2vw,20.{_HUGE}px)",
        f"clamp(14px,{_HUGE}vw,20px)",
        f"clamp({_HUGE}px,2vw,20px)",
    ],
)
@pytest.mark.parametrize("where", ["inline", "sheet"])
def test_a_number_past_the_conversion_limit_never_blanks_the_message(size: str, where: str) -> None:
    html = (
        f'<p>before</p><p style="font-size:{size}">x</p>'
        if where == "inline"
        else f"<style>p.k{{font-size:{size}}}</style><p>before</p><p class=k>x</p>"
    )
    result = html_to_text(html)
    assert "before" in result.text
    assert NOTE_PARSE_FAILED not in result.notes
