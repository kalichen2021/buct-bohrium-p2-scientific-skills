#!/usr/bin/env python3
"""Export a matplotlib make_figure() and preflight the actual output file.

Usage: export_artwork.py <requirements.json> <artwork.py> <output-directory>
Exit 0: all checks passed; 2: export exists but a check failed; 1: execution error.
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import importlib.util
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import warnings
import zlib
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.collections import Collection
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.text import Text
from PIL import Image
import numpy as np


UNITS = {"in": 1.0, "inch": 1.0, "inches": 1.0, "mm": 1 / 25.4,
         "cm": 1 / 2.54, "pt": 1 / 72.0, "point": 1 / 72.0}
FORMATS = {".tif": "TIFF", ".tiff": "TIFF", ".pdf": "PDF", ".eps": "EPS"}
TIFF_COMPRESSION = {"none": "raw", "raw": "raw", "uncompressed": "raw",
                    "lzw": "tiff_lzw", "tiff_lzw": "tiff_lzw",
                    "deflate": "tiff_adobe_deflate", "adobe_deflate": "tiff_adobe_deflate",
                    "zip": "tiff_adobe_deflate"}
COMPRESSION_TAGS = {1: "none", 5: "lzw", 8: "deflate", 32946: "deflate", 7: "jpeg"}


class ExportError(Exception):
    pass


def first(mapping, names, default=None):
    for name in names:
        if name in mapping and mapping[name] is not None:
            return mapping[name]
    return default


def length_inches(value, default_unit="in"):
    if isinstance(value, str):
        match = re.fullmatch(r"\s*([0-9.]+)\s*([A-Za-z]+)?\s*", value)
        if not match:
            raise ExportError(f"Invalid length: {value!r}")
        value = float(match.group(1))
        default_unit = match.group(2) or default_unit
    unit = UNITS.get(str(default_unit).lower())
    if unit is None or not isinstance(value, (int, float)) or value <= 0:
        raise ExportError(f"Invalid length or unit: {value!r} {default_unit!r}")
    return float(value) * unit


def byte_limit(value, unit="bytes"):
    if value is None:
        return None
    if isinstance(value, str):
        match = re.fullmatch(r"\s*([0-9.]+)\s*([KMkm]?)[Bb]?\s*", value)
        if not match:
            raise ExportError(f"Invalid byte limit: {value!r}")
        value = float(match.group(1))
        unit = {"": "bytes", "K": "KB", "M": "MB"}[match.group(2).upper()]
    multiplier = {"bytes": 1, "kb": 1000, "mb": 1000000,
                  "kib": 1024, "mib": 1024 ** 2}.get(str(unit).lower())
    if multiplier is None:
        raise ExportError(f"Invalid byte-limit unit: {unit!r}")
    return int(float(value) * multiplier)


def parse_requirements(config):
    file_name = config.get("file_name")
    if not isinstance(file_name, str) or not file_name or Path(file_name).name != file_name:
        raise ExportError("file_name must be a plain filename, without a path")
    suffix = Path(file_name).suffix.lower()
    if suffix not in FORMATS:
        raise ExportError("file_name must end in .tif, .tiff, .pdf, or .eps")
    fmt = FORMATS[suffix]
    declared = str(config.get("format", fmt)).lower().lstrip(".")
    aliases = {"tif": "tiff", "ps": "eps"}
    if aliases.get(declared, declared) != fmt.lower():
        raise ExportError("format and file_name extension disagree")

    size = first(config, ["size", "dimensions", "physical_size"], {}) or {}
    if not isinstance(size, dict):
        raise ExportError("size/dimensions must be an object")
    unit = first(config, ["units", "unit"], size.get("units", size.get("unit", "in")))
    width = first(config, ["width_inches", "width_in"], None)
    height = first(config, ["height_inches", "height_in"], None)
    for suffix, suffix_unit in (("mm", "mm"), ("cm", "cm"), ("pt", "pt")):
        if width is None and f"width_{suffix}" in config:
            width = length_inches(config[f"width_{suffix}"], suffix_unit)
        if height is None and f"height_{suffix}" in config:
            height = length_inches(config[f"height_{suffix}"], suffix_unit)
    if width is not None:
        width = length_inches(width, "in")
    else:
        width = length_inches(first(config, ["width", "physical_width"], size.get("width")), unit)
    if height is not None:
        height = length_inches(height, "in")
    else:
        height = length_inches(first(config, ["height", "physical_height"], size.get("height")), unit)
    dpi = int(first(config, ["dpi", "resolution_dpi", "resolution"], 300))
    if dpi <= 0:
        raise ExportError("dpi must be positive")

    mode = str(first(config, ["color_mode", "colour_mode", "color_space"], "RGB")).upper()
    mode = {"GREYSCALE": "L", "GRAYSCALE": "L", "GRAY": "L", "GREY": "L"}.get(mode, mode)
    compression = config.get("compression")
    if isinstance(compression, dict):
        compression = first(compression, ["type", "name", "method"], "none")
    if compression is not None:
        compression = str(compression).lower()

    font = first(config, ["font", "fonts"], {})
    if isinstance(font, str):
        font = {"family": font}
    family = first(config, ["font_family", "font_name"], first(font, ["family", "name"]))
    embed = first(config, ["embed_fonts", "font_embedding"], first(font, ["embed", "embedded"]))
    font_type = first(config, ["font_type", "fonttype"], first(font, ["type", "fonttype"]))
    if font_type is not None:
        font_type = int(str(font_type).lower().replace("type", ""))
        if font_type not in (3, 42):
            raise ExportError("font_type must be 3 or 42")

    transparency = config.get("transparency")
    preserve = first(config, ["preserve_transparency", "transparent", "transparent_background"], None)
    if isinstance(transparency, bool):
        preserve = transparency
    elif isinstance(transparency, str):
        preserve = transparency.lower() in ("preserve", "transparent", "true", "yes")
    elif isinstance(transparency, dict):
        preserve = first(transparency, ["preserve", "enabled", "transparent"], preserve)
        if transparency.get("flatten") is True:
            preserve = False
    if config.get("flatten_transparency") is True:
        preserve = False
    if mode == "RGBA" and preserve is None:
        preserve = True
    preserve_vector = bool(first(config, ["preserve_vector", "vector_required", "keep_vector"],
                                 fmt in ("PDF", "EPS")))

    line_width = first(config, ["min_line_width_pt", "minimum_line_width_pt",
                                "min_linewidth_pt", "line_width_pt"], None)
    if line_width is None and isinstance(config.get("line_width"), (int, float)):
        line_width = config["line_width"]
    if isinstance(config.get("line_width"), dict):
        line_width = first(config["line_width"], ["min_pt", "minimum_pt", "pt"], line_width)
    line_width = (length_inches(line_width, "pt") * 72 if isinstance(line_width, str)
                  else float(line_width) if line_width is not None else None)

    file_size = config.get("file_size", {}) if isinstance(config.get("file_size", {}), dict) else {}
    max_bytes = first(config, ["max_bytes", "max_file_size_bytes", "file_size_limit_bytes"],
                      first(file_size, ["max_bytes", "maximum_bytes"]))
    if max_bytes is None:
        value = first(config, ["max_file_size", "file_size_limit"], file_size.get("max"))
        max_bytes = byte_limit(value)
    if max_bytes is None:
        for key, unit in (("max_file_size_mb", "MB"), ("max_file_size_mib", "MiB"),
                          ("file_size_limit_mb", "MB"), ("max_file_size_kb", "KB")):
            if key in config:
                max_bytes = byte_limit(config[key], unit)
                break
    return {"file_name": file_name, "format": fmt, "width": width, "height": height,
            "dpi": dpi, "mode": mode, "compression": compression, "family": family,
            "embed": embed, "font_type": font_type or 42, "preserve_transparency": preserve,
            "preserve_vector": preserve_vector, "min_line_width": line_width,
            "max_bytes": max_bytes}


def load_figure(script_path):
    script_path = script_path.resolve()
    spec = importlib.util.spec_from_file_location("artwork_input_" + str(os.getpid()), script_path)
    if spec is None or spec.loader is None:
        raise ExportError(f"Cannot import {script_path}")
    module = importlib.util.module_from_spec(spec)
    old_cwd = Path.cwd()
    try:
        os.chdir(script_path.parent)
        spec.loader.exec_module(module)
        if not callable(getattr(module, "make_figure", None)):
            raise ExportError("Input script does not define callable make_figure()")
        figure = module.make_figure()
    finally:
        os.chdir(old_cwd)
    if not isinstance(figure, Figure):
        raise ExportError("make_figure() did not return matplotlib.figure.Figure")
    return figure


def apply_figure_requirements(fig, req):
    # Render TIFF directly at the nearest requested pixel count; never resample afterward.
    width, height = req["width"], req["height"]
    if req["format"] == "TIFF":
        width = math.nextafter(round(width * req["dpi"]) / req["dpi"], math.inf)
        height = math.nextafter(round(height * req["dpi"]) / req["dpi"], math.inf)
    fig.set_size_inches(width, height, forward=True)
    if req["family"]:
        try:
            font_path = font_manager.findfont(font_manager.FontProperties(family=req["family"]),
                                              fallback_to_default=False)
        except ValueError as exc:
            raise ExportError(f"Requested font is unavailable: {req['family']}: {exc}") from exc
        for text in fig.findobj(match=Text):
            text.set_fontfamily(req["family"])
    else:
        font_path = None
    if req["min_line_width"] is not None:
        minimum = req["min_line_width"]
        for artist in fig.findobj():
            if isinstance(artist, Line2D) and artist.get_linewidth() > 0:
                artist.set_linewidth(max(minimum, float(artist.get_linewidth())))
            elif isinstance(artist, Patch) and artist.get_linewidth() > 0:
                artist.set_linewidth(max(minimum, float(artist.get_linewidth())))
            elif isinstance(artist, Collection):
                widths = np.asarray(artist.get_linewidths(), dtype=float)
                if widths.size:
                    artist.set_linewidths(np.where(widths > 0, np.maximum(widths, minimum), widths))
    if fig.get_layout_engine() is None:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            fig.tight_layout(pad=0.45)
            layout_warnings = [str(item.message) for item in caught]
    else:
        layout_warnings = []
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    # Figure.get_tightbbox() is already expressed in figure inches.
    bbox = fig.get_tightbbox(renderer)
    bounds = {"left_in": bbox.x0, "bottom_in": bbox.y0,
              "right_in": bbox.x1, "top_in": bbox.y1}
    tolerance = 0.02
    inside = (bounds["left_in"] >= -tolerance and bounds["bottom_in"] >= -tolerance and
              bounds["right_in"] <= req["width"] + tolerance and
              bounds["top_in"] <= req["height"] + tolerance)
    widths = []
    for artist in fig.findobj():
        if isinstance(artist, (Line2D, Patch)):
            width = float(artist.get_linewidth() or 0)
            if width > 0:
                widths.append(width)
        elif isinstance(artist, Collection):
            widths.extend(float(x) for x in np.asarray(artist.get_linewidths()).ravel() if x > 0)
    return {"font_path": font_path, "layout_warnings": layout_warnings,
            "bounds": bounds, "inside": inside,
            "min_source_line_width": min(widths) if widths else None,
            "has_text": any(t.get_text().strip() for t in fig.findobj(match=Text))}


def transparent_artist(artist):
    alpha = artist.get_alpha() if hasattr(artist, "get_alpha") else None
    if alpha is not None:
        values = np.asarray(alpha, dtype=float)
        if np.any((values > 0) & (values < 1)):
            return True
    colors = []
    try:
        if isinstance(artist, Collection):
            colors = [artist.get_facecolors(), artist.get_edgecolors()]
        elif isinstance(artist, Patch):
            colors = [artist.get_facecolor(), artist.get_edgecolor()]
        elif isinstance(artist, Line2D):
            colors = [artist.get_color(), artist.get_markerfacecolor(), artist.get_markeredgecolor()]
        elif isinstance(artist, Text):
            colors = [artist.get_color()]
        for color in colors:
            array = np.asarray(color)
            if array.size:
                opacity = np.asarray(matplotlib.colors.to_rgba_array(color))[:, 3]
                # Alpha zero is an empty paint, not a translucent visible artist.
                if np.any((opacity > 0) & (opacity < 1)):
                    return True
    except (ValueError, TypeError):
        return False
    return False


def composite_on_white(color, alpha=None):
    """Return an opaque white-composited color, preserving a truly empty paint."""
    rgba = np.array(matplotlib.colors.to_rgba(color), dtype=float)
    if alpha is not None:
        rgba[3] *= float(alpha)
    opacity = float(np.clip(rgba[3], 0, 1))
    if opacity == 0:
        return (0.0, 0.0, 0.0, 0.0)
    return tuple(opacity * channel + (1 - opacity) for channel in rgba[:3])


def composite_colors(colors):
    array = np.asarray(colors)
    if not array.size:
        return colors
    return [composite_on_white(color) for color in np.atleast_2d(array)]


def flatten_artists_on_white(fig):
    """Composite translucent colors without rasterizing any vector artist."""
    composited = 0
    for artist in fig.findobj():
        translucent = artist is not fig and transparent_artist(artist)
        handled = True
        if isinstance(artist, Line2D):
            color = artist.get_color()
            face = color if artist.get_markerfacecolor() == "auto" else artist.get_markerfacecolor()
            edge = color if artist.get_markeredgecolor() == "auto" else artist.get_markeredgecolor()
            artist.set_color(composite_on_white(color, artist.get_alpha()))
            artist.set_markerfacecolor(composite_on_white(face, artist.get_alpha()))
            artist.set_markeredgecolor(composite_on_white(edge, artist.get_alpha()))
            artist.set_alpha(None)
        elif isinstance(artist, Collection):
            if np.asarray(artist.get_facecolors()).size:
                artist.set_facecolors(composite_colors(artist.get_facecolors()))
            if np.asarray(artist.get_edgecolors()).size:
                artist.set_edgecolors(composite_colors(artist.get_edgecolors()))
            artist.set_alpha(None)
        elif isinstance(artist, Patch):
            artist.set_facecolor(composite_on_white(artist.get_facecolor(), artist.get_alpha()))
            artist.set_edgecolor(composite_on_white(artist.get_edgecolor(), artist.get_alpha()))
            artist.set_alpha(None)
        elif isinstance(artist, Text):
            artist.set_color(composite_on_white(artist.get_color(), artist.get_alpha()))
            artist.set_alpha(None)
        else:
            handled = False
        if handled and translucent:
            composited += 1
    return composited


def render_figure_image(fig, req, transparent):
    buffer = io.BytesIO()
    fig.savefig(buffer, format="png", dpi=req["dpi"], transparent=transparent,
                facecolor="none" if transparent else "white", edgecolor="none")
    buffer.seek(0)
    image = Image.open(buffer)
    image.load()
    return image


def save_tiff(fig, req, output):
    transparent = req["preserve_transparency"] is True
    image = render_figure_image(fig, req, transparent)
    if req["mode"] == "RGBA":
        image = image.convert("RGBA")
    elif req["mode"] == "RGB":
        image = image.convert("RGB")
    elif req["mode"] == "L":
        image = image.convert("L")
    elif req["mode"] == "CMYK":
        image = image.convert("RGB").convert("CMYK")
    else:
        raise ExportError(f"Unsupported TIFF color_mode: {req['mode']}")
    compression = TIFF_COMPRESSION.get(req["compression"] or "none")
    if compression is None:
        raise ExportError(f"Unsupported TIFF compression: {req['compression']}")
    image.save(output, format="TIFF", dpi=(req["dpi"], req["dpi"]), compression=compression)
    return {"pixels": list(image.size), "rasterized_transparent_artists": 0}


def pdf_objects(raw):
    objects = {}
    for match in re.finditer(rb"(?m)(\d+)\s+(\d+)\s+obj\b(.*?)\bendobj", raw, re.S):
        objects[int(match.group(1))] = match.group(3)
    return objects


def pdf_streams(raw):
    streams = []
    for match in re.finditer(rb"stream\r?\n", raw):
        end = raw.find(b"endstream", match.end())
        if end < 0:
            continue
        data = raw[match.end():end].rstrip(b"\r\n")
        try:
            data = zlib.decompress(data)
        except zlib.error:
            pass
        streams.append(data)
    return streams


def inspect_pdf(path):
    raw = path.read_bytes()
    if not raw.startswith(b"%PDF-") or b"%%EOF" not in raw[-2048:]:
        raise ExportError("PDF header or EOF marker is missing")
    boxes = re.findall(rb"/MediaBox\s*\[\s*([0-9.]+)\s+([0-9.]+)\s+([0-9.]+)\s+([0-9.]+)\s*\]", raw)
    if not boxes:
        raise ExportError("PDF MediaBox is missing")
    box = [float(x) for x in boxes[0]]
    objects = pdf_objects(raw)
    fonts = []
    for number, body in objects.items():
        if not re.search(rb"/Type\s*/Font\b", body):
            continue
        name_match = re.search(rb"/BaseFont\s*/([^\s/<>()\[\]]+)", body)
        subtype_match = re.search(rb"/Subtype\s*/([^\s/<>()\[\]]+)", body)
        name = name_match.group(1).decode("latin1") if name_match else "unknown"
        subtype = subtype_match.group(1).decode("latin1") if subtype_match else "unknown"
        embedded = subtype == "Type3"  # Type 3 glyph procedures are in the PDF itself.
        descriptor = re.search(rb"/FontDescriptor\s+(\d+)\s+\d+\s+R", body)
        if descriptor and not embedded:
            desc = objects.get(int(descriptor.group(1)), b"")
            embedded = bool(re.search(rb"/FontFile(?:2|3)?\b", desc))
        fonts.append({"name": name, "subtype": subtype, "embedded": embedded})
    for font in fonts:  # A Type 0 wrapper uses an embedded descendant CID font.
        if font["subtype"] == "Type0":
            font["embedded"] = any(other is not font and other["name"] == font["name"]
                                   and other["embedded"] for other in fonts)
    streams = pdf_streams(raw)
    vector = any(re.search(rb"(?:\s|^)(?:m|l|c|re)(?:\s|$)", stream) for stream in streams)
    widths = [float(x) for stream in streams for x in re.findall(rb"([0-9]*\.?[0-9]+)\s+w\b", stream)]
    widths = [width for width in widths if width > 0]  # zero-width clipping paths are not strokes
    alpha = bool(re.search(rb"/SMask\b|/(?:ca|CA)\s+0\.[0-9]+", raw + b"\n" + b"\n".join(streams)))
    operators = raw + b"\n" + b"\n".join(streams)
    cmyk = b"/DeviceCMYK" in raw or re.search(rb"(?:\s|^)(?:k|K)(?:\s|$)", operators) is not None
    rgb = b"/DeviceRGB" in raw or re.search(rb"(?:\s|^)(?:rg|RG)(?:\s|$)", operators) is not None
    gray = not cmyk and not rgb and (b"/DeviceGray" in raw or
                                    re.search(rb"(?:\s|^)(?:g|G)(?:\s|$)", operators) is not None)
    raster_image = re.search(rb"/Subtype\s*/Image\b", raw) is not None
    return {"format": "PDF", "width": (box[2] - box[0]) / 72, "height": (box[3] - box[1]) / 72,
            "fonts": fonts, "vector": vector, "line_widths": widths,
            "alpha": alpha,
            "fill_alpha_values": sorted({float(x) for x in re.findall(rb"/ca\s+([0-9.]+)", raw)}),
            "stroke_alpha_values": sorted({float(x) for x in re.findall(rb"/CA\s+([0-9.]+)", raw)}),
            "raster_image": raster_image,
            "raster_evidence": ["/Subtype /Image"] if raster_image else [],
            "color_mode": "CMYK" if cmyk else ("L" if gray else "RGB"),
            "compressed_streams": b"/FlateDecode" in raw,
            "pages": len(re.findall(rb"/Type\s*/Page\b", raw))}


def eps_executable_text(text):
    """Blank PostScript comments and string data before operator scanning.

    DSC lines, ordinary comments, literal strings (including nested/escaped
    parentheses), hexadecimal strings and ASCII85 strings are not executable
    operators.  A space replaces each removed region so adjacent real tokens
    cannot be joined accidentally; line endings outside those regions remain.
    """
    output = []
    index = 0
    while index < len(text):
        char = text[index]
        if char == "%":
            index += 1
            while index < len(text) and text[index] not in "\r\n":
                index += 1
            output.append(" ")
        elif char == "(":
            depth = 1
            index += 1
            while index < len(text) and depth:
                current = text[index]
                if current == "\\":
                    index += 1
                    if index < len(text):
                        if text[index] == "\r" and index + 1 < len(text) and text[index + 1] == "\n":
                            index += 2
                        else:
                            index += 1
                    continue
                if current == "(":
                    depth += 1
                elif current == ")":
                    depth -= 1
                index += 1
            output.append(" ")
        elif text.startswith("<<", index):
            output.append("<<")
            index += 2
        elif char == "<":
            if text.startswith("<~", index):
                end = text.find("~>", index + 2)
                index = len(text) if end < 0 else end + 2
            else:
                end = text.find(">", index + 1)
                index = len(text) if end < 0 else end + 1
            output.append(" ")
        else:
            output.append(char)
            index += 1
    return "".join(output)


def eps_postscript_tokens(text):
    """Tokenize executable PostScript after comments and strings are blanked.

    PostScript regular names end at whitespace or any delimiter, not just at
    whitespace.  Keep delimiters as separate tokens and keep the slash on a
    literal name, so ``/image`` cannot be mistaken for the ``image`` operator.
    ``eps_executable_text`` has already consumed comments and string objects;
    their former contents therefore never enter this token stream.
    """
    whitespace = "\x00\t\n\x0c\r "
    delimiters = "()<>[]{}/%"
    tokens = []
    index = 0
    while index < len(text):
        char = text[index]
        if char in whitespace:
            index += 1
            continue
        if char in delimiters:
            if text.startswith("<<", index) or text.startswith(">>", index):
                tokens.append(text[index:index + 2])
                index += 2
                continue
            tokens.append(char)
            index += 1
            if char == "/":
                # A slash introduces one literal name; retain it as part of
                # that token rather than exposing its name as an operator.
                start = index
                while index < len(text) and text[index] not in whitespace + delimiters:
                    index += 1
                tokens[-1] += text[start:index]
            continue
        start = index
        while index < len(text) and text[index] not in whitespace + delimiters:
            index += 1
        tokens.append(text[start:index])
    return tokens


def inspect_eps(path):
    raw = path.read_bytes()
    if not raw.startswith(b"%!PS-Adobe") or b"EPSF" not in raw[:100] or b"showpage" not in raw[-2048:]:
        raise ExportError("EPS header, EPSF marker, or final showpage is missing")
    match = re.search(rb"^%%HiResBoundingBox:\s*(-?[0-9.]+)\s+(-?[0-9.]+)\s+(-?[0-9.]+)\s+(-?[0-9.]+)", raw, re.M)
    if not match:
        match = re.search(rb"^%%BoundingBox:\s*(-?[0-9.]+)\s+(-?[0-9.]+)\s+(-?[0-9.]+)\s+(-?[0-9.]+)", raw, re.M)
    if not match:
        raise ExportError("EPS BoundingBox is missing")
    box = [float(x) for x in match.groups()]
    text = raw.decode("latin1", errors="replace")
    names = re.findall(r"/BaseFont\s*/([^\s/<>()\[\]]+)|/FontName\s*/([^\s/<>()\[\]]+)", text)
    names = [a or b for a, b in names]
    documented = re.findall(r"^%%Document(?:Fonts|NeededResources):\s*(.*)$", text, re.M)
    # Read each declared font's primary type, not Type 42's conditional Type 3 fallback.
    declared_types = re.findall(r"/FontName\s*/[^\s/<>()\[\]]+(?:(?!/FontName).){0,2000}?/FontType\s+(3|42)\b",
                                text, re.S)
    font_types = sorted(set(int(x) for x in declared_types))
    embedded_markers = re.findall(r"^%%BeginFont:\s*(.*)$|^%%BeginResource:\s*font\s+(.*)$", text, re.M)
    embedded_names = [a or b for a, b in embedded_markers]
    fonts = [{"name": name, "font_types": font_types,
              "embedded": bool(embedded_names) or "sfnts" in text or "/FontType 3" in text}
             for name in sorted(set(names))]
    vector = bool(re.search(r"(?:\s|^)(?:m|lineto|moveto|curveto|rlineto)(?:\s|$)", text))
    widths = [float(x) for x in re.findall(r"([0-9]*\.?[0-9]+)\s+setlinewidth\b", text)]
    widths = [width for width in widths if width > 0]
    # PDF-style w operators are not EPS operators; only setlinewidth is measured.
    cmyk = bool(re.search(r"false\s+4\s+colorimage|/DeviceCMYK|setcmykcolor", text))
    rgb = bool(re.search(r"false\s+3\s+colorimage|/DeviceRGB|setrgbcolor", text))
    gray = not cmyk and not rgb and bool(re.search(r"false\s+1\s+colorimage|/DeviceGray|setgray", text))
    # Raster evidence must come from executable PostScript, never DSC comments,
    # titles, filenames, literal strings, or encoded string payloads.
    executable = eps_executable_text(text)
    tokens = eps_postscript_tokens(executable)
    raster_patterns = {
        "colorimage": r"\bcolorimage\b",
        "imagemask": r"\bimagemask\b",
        "image_type_dictionary": r"/ImageType\s+1\b",
        "image_subtype_dictionary": r"/Subtype\s*/Image\b",
        "image_matrix_dictionary": r"/ImageMatrix\b",
    }
    evidence = [name for name, pattern in raster_patterns.items() if re.search(pattern, executable)]
    if "image" in tokens:
        evidence.insert(2, "image_operator")
    return {"format": "EPS", "width": (box[2] - box[0]) / 72, "height": (box[3] - box[1]) / 72,
            "fonts": fonts, "documented_fonts": documented, "font_types": font_types,
            "vector": vector, "line_widths": widths, "alpha": False,
            "color_mode": "CMYK" if cmyk else ("L" if gray else "RGB"),
            "raster_image": bool(evidence), "raster_evidence": evidence}


def save_vector(fig, req, output):
    fmt = req["format"]
    native_color = req["mode"] in ("RGB", "RGBA") and (fmt != "EPS" or req["mode"] == "RGB")
    flatten = req["preserve_transparency"] is False
    transparent_total = sum(artist is not fig and transparent_artist(artist) for artist in fig.findobj())
    source_rasterized = sum(artist is not fig and transparent_artist(artist)
                            and bool(getattr(artist, "get_rasterized", lambda: False)())
                            for artist in fig.findobj())
    # EPS/PDF vector flattening is color compositing, never set_rasterized(True).
    composited = flatten_artists_on_white(fig) if flatten and native_color else 0
    if native_color:
        rc = {"pdf.fonttype": req["font_type"], "ps.fonttype": req["font_type"],
              "pdf.use14corefonts": False, "ps.useafm": False,
              "pdf.compression": 0 if req["compression"] == "none" else 6}
        if req["family"]:
            rc["font.family"] = req["family"]
        backend_stderr = io.StringIO()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            with matplotlib.rc_context(rc), contextlib.redirect_stderr(backend_stderr):
                if fmt == "PDF":
                    fig.savefig(output, format="PDF", dpi=req["dpi"],
                                transparent=req["preserve_transparency"] is True,
                                facecolor="none" if req["preserve_transparency"] is True else "white",
                                edgecolor="none", metadata={"Creator": "export_artwork.py", "CreationDate": None})
                else:
                    fig.savefig(output, format="EPS", dpi=req["dpi"],
                                transparent=False, facecolor="white", edgecolor="none",
                                metadata={"Creator": "export_artwork.py"})
        messages = [str(item.message) for item in caught]
        messages += [line.strip() for line in backend_stderr.getvalue().splitlines() if line.strip()]
        messages = list(dict.fromkeys(messages))
        return {"native": True, "transparent_artists": transparent_total,
                "rasterized_transparent_artists": source_rasterized,
                "exporter_rasterized_transparent_artists": 0,
                "composited_transparent_artists": composited,
                "flattening_method": "white color compositing without rasterization" if flatten else "not_requested",
                "warnings": messages}
    # Pillow writes a genuinely rendered CMYK/gray raster, not a relabeled RGB file.
    image = render_figure_image(fig, req, False)
    image = image.convert("RGB").convert("CMYK") if req["mode"] == "CMYK" else image.convert(req["mode"])
    if fmt == "PDF":
        image.save(output, format="PDF", resolution=req["dpi"])
    else:
        image.save(output, format="EPS", resolution=req["dpi"])
    return {"native": False, "transparent_artists": transparent_total,
            "rasterized_transparent_artists": source_rasterized,
            "exporter_rasterized_transparent_artists": 0,
            "composited_transparent_artists": composited,
            "flattening_method": "whole-page raster fallback", "warnings": [],
            "pixels": list(image.size)}


def render_pdf(path, output_dir, dpi):
    executable = shutil.which("pdftoppm")
    if not executable:
        return {"status": "not_run", "reason": "pdftoppm not found"}
    prefix = output_dir / (path.stem + ".preflight")
    argv = [executable, "-f", "1", "-l", "1", "-singlefile", "-r", str(min(dpi, 180)),
            "-png", str(path), str(prefix)]
    completed = subprocess.run(argv, capture_output=True, text=True, timeout=90)
    result = {"status": "passed" if completed.returncode == 0 else "failed",
              "argv": argv, "returncode": completed.returncode,
              "stderr": completed.stderr.strip()}
    if completed.returncode == 0:
        image = Image.open(str(prefix) + ".png")
        image.load()
        result["preview"] = prefix.name + ".png"
        result["pixels"] = list(image.size)
        result["edge"] = edge_metrics(image)
        image.close()
    return result


def edge_metrics(image):
    rgba = image.convert("RGBA")
    array = np.asarray(rgba)
    if array.shape[2] == 4 and array[:, :, 3].min() < 255:
        mask = array[:, :, 3] > 10
    else:
        rgb = np.asarray(image.convert("RGB"), dtype=np.int16)
        background = rgb[0, 0]
        mask = np.max(np.abs(rgb - background), axis=2) > 12
    edge = np.concatenate((mask[0, :], mask[-1, :], mask[:, 0], mask[:, -1]))
    ys, xs = np.nonzero(mask)
    bounds = [int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())] if len(xs) else None
    return {"edge_content_pixels": int(edge.sum()), "content_bbox_px": bounds}


def save_tiff_preview(path, output_dir):
    with Image.open(path) as image:
        image.load()
        preview = output_dir / (path.stem + ".preflight.png")
        image.save(preview, format="PNG")
        return {"status": "passed", "opened_with": "Pillow", "preview": preview.name,
                "pixels": list(image.size), "edge": edge_metrics(image)}


def inspect_tiff(path):
    with Image.open(path) as image:
        image.load()
        dpi = image.info.get("dpi", (None, None))
        tag = int(image.tag_v2.get(259, 1))
        return {"format": image.format, "mode": image.mode, "pixels": list(image.size),
                "dpi": [float(dpi[0]), float(dpi[1])] if dpi[0] else None,
                "width": image.width / float(dpi[0]) if dpi[0] else None,
                "height": image.height / float(dpi[1]) if dpi[1] else None,
                "compression": COMPRESSION_TAGS.get(tag, f"unknown tag {tag}")}


def atomic_write_json(path, value, sort_keys=False):
    """Write complete JSON in the destination directory, then atomically replace it."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=sort_keys) + "\n",
                             encoding="utf-8")
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def write_report(output_dir, report):
    report["all_pass"] = bool(report["checks"]) and all(c["pass"] for c in report["checks"].values())
    atomic_write_json(output_dir / "preflight.json", report, sort_keys=True)


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def deep_merge(base, patch):
    """Recursively merge dictionaries without discarding unowned arrays or fields."""
    if isinstance(base, dict) and isinstance(patch, dict):
        merged = copy.deepcopy(base)
        for key, value in patch.items():
            merged[key] = deep_merge(merged[key], value) if key in merged else copy.deepcopy(value)
        return merged
    return copy.deepcopy(patch)


def resolve_result_path(contract, result_root, injected_root):
    """Resolve result_file inside the delivery root, mapping official paths in tests."""
    raw = contract.get("result_file", "result.json")
    if not isinstance(raw, str) or not raw.strip():
        raise ExportError("output_contract.result_file must be a nonempty string")
    official_prefix = "/app/output/"
    if injected_root and raw.startswith(official_prefix):
        target = result_root / raw[len(official_prefix):]
    else:
        candidate = Path(raw)
        target = candidate if candidate.is_absolute() else result_root / candidate
    target = target.resolve()
    try:
        target.relative_to(result_root.resolve())
    except ValueError as exc:
        raise ExportError("output_contract.result_file must remain inside the result root") from exc
    if target == result_root.resolve():
        raise ExportError("output_contract.result_file must name a file")
    return target


def resolve_artifact_locator(locator, base, result_path, output_dir, case_path):
    """Resolve a contract locator without assuming it is relative to the process cwd."""
    path = Path(locator)
    if path.is_absolute():
        return path.resolve()
    bases = {
        "result_json_parent": result_path.parent,
        "output_dir": output_dir,
        "output_root": output_dir,
        "case_json_parent": case_path.parent,
    }
    if base not in bases:
        raise ExportError(f"Unsupported output_contract.artifact_locator_base: {base!r}")
    return (bases[base] / path).resolve()


def artifact_result(name, spec, actual_path, base, result_path, output_dir, case_path):
    """Build truthful locator/byte/hash data for this run's artifact, or a missing file."""
    if spec is None:
        spec = {}
    if not isinstance(spec, dict):
        raise ExportError(f"output_contract.artifacts.{name} must be an object")
    locator = spec.get("path", spec.get("locator"))
    if locator is None and actual_path is not None:
        locator = Path(os.path.relpath(actual_path.resolve(), result_path.parent.resolve())).as_posix()
    if not isinstance(locator, str) or not locator:
        raise ExportError(f"Missing artifact locator for {name}")
    resolved = resolve_artifact_locator(locator, base, result_path, output_dir, case_path)
    if actual_path is not None and resolved != actual_path.resolve():
        raise ExportError(f"Contract locator for {name} does not resolve to this run's actual output")
    exists = actual_path is not None and actual_path.is_file()
    return {
        "path": locator,
        "exists": bool(exists),
        "bytes": actual_path.stat().st_size if exists else None,
        "sha256": sha256_file(actual_path) if exists else None,
    }, resolved


def preservation_differences(original, merged, owned=None, path="case"):
    """Find lost original data while allowing only explicit runtime-owned leaves to change."""
    differences = []
    if isinstance(original, dict):
        if not isinstance(merged, dict):
            return [f"{path}: object replaced by {type(merged).__name__}"]
        owned = owned if isinstance(owned, dict) else {}
        for key, value in original.items():
            child_path = f"{path}.{key}"
            if key not in merged:
                differences.append(f"{child_path}: missing")
            elif key in owned and not (isinstance(value, dict) and isinstance(owned[key], dict)):
                continue  # This scalar/array/object is explicitly owned by the runtime patch.
            else:
                differences.extend(preservation_differences(value, merged[key], owned.get(key), child_path))
    elif isinstance(original, list):
        if merged != original:
            differences.append(f"{path}: ordered array/scalar content changed")
    elif merged != original or type(merged) is not type(original):
        differences.append(f"{path}: value/type changed from {original!r} to {merged!r}")
    return differences


def exact_json_equal(left, right):
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return set(left) == set(right) and all(exact_json_equal(left[key], right[key]) for key in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(exact_json_equal(a, b) for a, b in zip(left, right))
    return left == right


def finalize_result(case, case_path, result_path, output_dir, report, exit_code, argv, figure_path):
    """Deep-merge and reload the complete case result for every export outcome."""
    contract = case.get("output_contract")
    if not isinstance(contract, dict):
        raise ExportError("Official case mode requires an object output_contract")
    if "case_id" not in case:
        raise ExportError("Official case mode requires case_id")
    status = contract.get("status")
    if not isinstance(status, dict) or not isinstance(status.get("field"), str) or not status["field"]:
        raise ExportError("output_contract.status.field is required")
    if "passed" not in status or "failed" not in status:
        raise ExportError("output_contract.status.passed/failed are required")
    preflight_path = output_dir / "preflight.json"
    base = contract.get("artifact_locator_base", "result_json_parent")
    specs = contract.get("artifacts", {})
    if not isinstance(specs, dict):
        raise ExportError("output_contract.artifacts must be an object")
    figure, resolved_figure = artifact_result(
        "figure", specs.get("figure"), figure_path, base, result_path, output_dir, case_path)
    preflight_artifact, resolved_preflight = artifact_result(
        "preflight", specs.get("preflight"), preflight_path, base, result_path, output_dir, case_path)
    failed_checks = sorted(name for name, item in report["checks"].items() if item["pass"] is False)
    failure_reasons = [
        f"{name}: required={report['checks'][name]['required']!r}; "
        f"measured={report['checks'][name]['measured']!r}" for name in failed_checks
    ]
    passed = exit_code == 0 and report["all_pass"] is True
    runtime_patch = {
        "result": {
            "case_id": case["case_id"],
            status["field"]: status["passed"] if passed else status["failed"],
            "export": {
                "exit_code": exit_code,
                "all_pass": report["all_pass"],
                "failed_checks": failed_checks,
                "failure_reasons": failure_reasons,
                "argv": list(argv),
            },
            "artifacts": {"figure": figure, "preflight": preflight_artifact},
        }
    }
    merged = deep_merge(case, runtime_patch)
    atomic_write_json(result_path, merged)

    # Reload all sources to catch truncation, stale hashes, lost deep fields and contradictions.
    reloaded_case = json.loads(case_path.read_text(encoding="utf-8"))
    reloaded_preflight = json.loads(preflight_path.read_text(encoding="utf-8"))
    reloaded_result = json.loads(result_path.read_text(encoding="utf-8"))
    expected = deep_merge(reloaded_case, runtime_patch)
    errors = preservation_differences(reloaded_case, reloaded_result, runtime_patch)
    if not exact_json_equal(reloaded_result, expected):
        errors.append("result does not equal the complete case plus the exact runtime patch")
    if reloaded_result.get("case_id") != reloaded_case["case_id"]:
        errors.append("root case_id changed")
    if reloaded_result.get("output_contract") != contract:
        errors.append("output_contract changed")
    runtime = reloaded_result.get("result", {})
    calculated = (bool(reloaded_preflight["checks"]) and
                  all(item["pass"] is True for item in reloaded_preflight["checks"].values()))
    actual_failed = [name for name, item in reloaded_preflight["checks"].items() if item["pass"] is False]
    export = runtime.get("export", {})
    if reloaded_preflight["all_pass"] is not calculated or export.get("all_pass") is not calculated:
        errors.append("all_pass is not the logical AND of current preflight checks")
    if export.get("exit_code") != exit_code:
        errors.append("export.exit_code does not match the process outcome")
    if export.get("failed_checks") != actual_failed:
        errors.append("export.failed_checks does not match current preflight")
    reasons = export.get("failure_reasons")
    if not isinstance(reasons, list) or len(reasons) != len(actual_failed):
        errors.append("failure_reasons do not correspond one-to-one with failed checks")
    expected_status = status["passed"] if exit_code == 0 and calculated else status["failed"]
    if runtime.get(status["field"]) != expected_status:
        errors.append("result status contradicts exit_code/all_pass")
    required = contract.get("required_runtime_fields", [])
    if not isinstance(required, list) or any(not isinstance(key, str) for key in required):
        errors.append("required_runtime_fields must be an array of strings")
    elif any(key not in runtime for key in required):
        errors.append("one or more required runtime fields are absent")
    for name, actual, resolved in (("figure", figure_path, resolved_figure),
                                   ("preflight", preflight_path, resolved_preflight)):
        item = runtime.get("artifacts", {}).get(name, {})
        locator = item.get("path")
        if not isinstance(locator, str) or resolve_artifact_locator(
                locator, base, result_path, output_dir, case_path) != resolved:
            errors.append(f"{name} locator changed or no longer resolves correctly")
            continue
        if actual is not None and resolved != actual.resolve():
            errors.append(f"{name} locator does not identify this run's output")
        exists = actual is not None and actual.is_file()
        if item.get("exists") is not exists:
            errors.append(f"{name} existence flag is not truthful")
        if exists:
            if item.get("bytes") != actual.stat().st_size or item.get("sha256") != sha256_file(actual):
                errors.append(f"{name} byte count or SHA-256 is stale")
        elif item.get("bytes") is not None or item.get("sha256") is not None:
            errors.append(f"missing {name} has fabricated byte/hash data")
    if errors:
        raise ExportError("Result contract reload failed: " + "; ".join(errors))
    return merged


def main(argv, case_file=None, result_root=None):
    if len(argv) != 4:
        print("Usage: export_artwork.py <requirements.json> <artwork.py> <output-directory>", file=sys.stderr)
        return 1
    requirements_path, script_path = Path(argv[1]), Path(argv[2])
    output_dir = Path(argv[3])
    env_case = os.environ.get("EXPORT_ARTWORK_CASE_FILE")
    env_root = os.environ.get("EXPORT_ARTWORK_RESULT_ROOT")
    case_path = Path(case_file if case_file is not None else env_case or "/input/case.json")
    injected_root = result_root is not None or env_root is not None
    delivery_root = Path(result_root if result_root is not None else env_root or "/app/output")
    case_mode = case_path.is_file()
    case = None
    result_path = None
    if case_mode:
        try:
            case = json.loads(case_path.read_text(encoding="utf-8"))
            if not isinstance(case, dict) or not isinstance(case.get("output_contract"), dict):
                raise ExportError("Official case JSON must be an object containing output_contract")
            result_path = resolve_result_path(case["output_contract"], delivery_root, injected_root)
            protected_inputs = {case_path.resolve(), requirements_path.resolve(), script_path.resolve()}
            if result_path in protected_inputs:
                raise ExportError("result_file must not overwrite an input file")
            result_path.parent.mkdir(parents=True, exist_ok=True)
            if result_path.exists():
                result_path.unlink()  # A stale result must never be mistaken for this run.
        except Exception as exc:
            print(f"Result contract initialization failed: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
    output_dir.mkdir(parents=True, exist_ok=True)
    report = {"file_name": None, "checks": {}, "warnings": [], "render": {"status": "not_run"}}
    fig = None
    output = None
    exit_code = 1

    def add(name, required, measured, passed):
        report["checks"][name] = {"required": required, "measured": measured, "pass": bool(passed)}

    try:
        config = json.loads(requirements_path.read_text(encoding="utf-8"))
        req = parse_requirements(config)
        output = output_dir / req["file_name"]
        if output.exists():
            output.unlink()  # Do not associate an artifact left by an earlier invocation.
        report["file_name"] = req["file_name"]
        report["requirements"] = req
        fig = load_figure(script_path)
        source = apply_figure_requirements(fig, req)
        report["warnings"] = source["layout_warnings"]
        add("canvas_containment", True, source["bounds"], source["inside"])
        if req["format"] == "TIFF":
            save_tiff(fig, req, output)
            info = inspect_tiff(output)
            report["render"] = save_tiff_preview(output, output_dir)
        else:
            save_info = save_vector(fig, req, output)
            info = inspect_pdf(output) if req["format"] == "PDF" else inspect_eps(output)
            report["export"] = save_info
            report["warnings"] += save_info.get("warnings", [])
            for message in save_info.get("warnings", []):
                print(message, file=sys.stderr)
            if req["format"] == "PDF":
                report["render"] = render_pdf(output, output_dir, req["dpi"])
            else:
                report["render"] = {"status": "structure_only",
                                    "reason": "No EPS renderer invoked; only EPS structure, BoundingBox and resources checked"}

        actual_size = output.stat().st_size
        add("file_readable", True, {"bytes": actual_size, "format": info.get("format", req["format"])},
            actual_size > 0)
        add("format", req["format"], info.get("format", req["format"]),
            info.get("format", req["format"]) == req["format"])
        tolerance = 0.51 / req["dpi"] + 0.0001
        size_ok = (info["width"] is not None and abs(info["width"] - req["width"]) <= tolerance and
                   abs(info["height"] - req["height"]) <= tolerance)
        add("physical_size_inches", [req["width"], req["height"]], [info["width"], info["height"]], size_ok)
        if req["format"] == "TIFF":
            dpi_ok = info["dpi"] is not None and all(abs(x - req["dpi"]) < 0.01 for x in info["dpi"])
            add("dpi", req["dpi"], info["dpi"], dpi_ok)
            add("color_mode", req["mode"], info["mode"], info["mode"] == req["mode"])
            if req["compression"] is not None:
                expected_compression = "none" if TIFF_COMPRESSION.get(req["compression"]) == "raw" else req["compression"]
                expected_compression = {"tiff_lzw": "lzw", "tiff_adobe_deflate": "deflate"}.get(expected_compression,
                                                                                                 expected_compression)
                add("compression", expected_compression, info["compression"], info["compression"] == expected_compression)
        else:
            raster_present = bool(info.get("raster_image", False))
            add("rasterization_dpi", req["dpi"],
                {"configured_export_dpi": req["dpi"], "intrinsic_page_dpi": None,
                 "raster_image_present": raster_present,
                 "status": "not_applicable_vector_only" if not raster_present
                           else "raster_present_effective_dpi_not_measured"},
                not raster_present)
            color_ok = info["color_mode"] == ("RGB" if req["mode"] == "RGBA" else req["mode"])
            add("color_mode", req["mode"], info["color_mode"], color_ok)
            if req["compression"] is not None:
                if req["format"] == "PDF":
                    actual_compression = "flate" if info["compressed_streams"] else "none"
                    wanted = ("none" if req["compression"] in ("none", "raw", "uncompressed")
                              else "flate" if req["compression"] in ("flate", "deflate", "adobe_deflate", "zip", "zlib")
                              else "unsupported")
                    add("compression", req["compression"], actual_compression, actual_compression == wanted)
                else:
                    add("compression", req["compression"], "uncompressed EPS",
                        req["compression"] in ("none", "raw", "uncompressed"))
            export_info = report.get("export", {})
            rasterized_artists = export_info.get("rasterized_transparent_artists", 0)
            rasterized = raster_present or rasterized_artists > 0
            fully_vector = bool(info.get("vector", False)) and not rasterized
            vector_measured = {"vector": fully_vector, "path_operators": bool(info.get("vector", False)),
                               "rasterized": rasterized, "raster_image_present": raster_present,
                               "raster_evidence": info.get("raster_evidence", []),
                               "rasterized_transparent_artists": rasterized_artists}
            add("preserve_vector", req["preserve_vector"], vector_measured,
                fully_vector if req["preserve_vector"] else True)

        if source["font_path"]:
            requested_key = re.sub(r"[^a-z0-9]", "", req["family"].lower())
            file_names = [font["name"].split("+")[-1] for font in info.get("fonts", [])]
            family_ok = (req["format"] == "TIFF" or not source["has_text"] or
                         any(re.sub(r"[^a-z0-9]", "", name.lower()).startswith(requested_key)
                             for name in file_names))
            add("font_family", req["family"], {"rendered_with": source["font_path"],
                                               "file_fonts": info.get("fonts", [])}, family_ok)
        if req["embed"] is not None:
            if req["format"] == "TIFF":
                embedded = False
            elif not source["has_text"]:
                embedded = True
            else:
                fonts = info.get("fonts", [])
                embedded = bool(fonts) and all(font["embedded"] for font in fonts)
            add("font_embedding", bool(req["embed"]),
                {"all_embedded": embedded, "fonts": info.get("fonts", [])},
                embedded if req["embed"] else True)
        if config.get("font_type") is not None or (isinstance(config.get("font"), dict) and
                                                   first(config["font"], ["type", "fonttype"]) is not None):
            if req["format"] == "PDF":
                types = [font["subtype"] for font in info.get("fonts", [])]
                actual_type = 3 if "Type3" in types else (
                    42 if any(value in types for value in ("TrueType", "CIDFontType2")) else None)
            elif req["format"] == "EPS":
                actual_type = info.get("font_types", [None])[0]
            else:
                actual_type = None
            add("font_type", req["font_type"], actual_type, actual_type == req["font_type"])

        if req["preserve_transparency"] is not None:
            if req["preserve_transparency"]:
                if req["format"] == "TIFF":
                    with Image.open(output) as check_image:
                        alpha_ok = check_image.mode == "RGBA" and check_image.getchannel("A").getextrema()[0] == 0
                    measured = {"mode": info["mode"], "transparent_background": alpha_ok}
                elif req["format"] == "PDF":
                    alpha_ok = report.get("export", {}).get("native", False)
                    measured = {"native_pdf_alpha_support": alpha_ok,
                                "alpha_operators_or_smask_present": info.get("alpha", False)}
                else:
                    alpha_ok = False
                    measured = {"supported_by_EPS": False, "native_EPS_alpha_support": False,
                                "raster_image_present": info.get("raster_image", False),
                                "raster_evidence": info.get("raster_evidence", [])}
            else:
                if req["format"] == "TIFF":
                    with Image.open(output) as check_image:
                        alpha_range = (check_image.getchannel("A").getextrema()
                                       if "A" in check_image.getbands() else None)
                    alpha_ok = alpha_range is None or alpha_range[0] == 255
                    measured = {"mode": info["mode"], "alpha_range": alpha_range,
                                "handling": "opaque background render"}
                else:
                    export_info = report.get("export", {})
                    total = export_info.get("transparent_artists", 0)
                    composited = export_info.get("composited_transparent_artists", 0)
                    fill_alphas = info.get("fill_alpha_values", [])
                    partial_fill_alpha = any(0 < value < 0.999999 for value in fill_alphas)
                    alpha_ok = ((export_info.get("native", False) and composited == total
                                 and not partial_fill_alpha)
                                or (not export_info.get("native", False)
                                    and info.get("raster_image", False)))
                    measured = {"handling": export_info.get("flattening_method"),
                                "transparent_artists": total,
                                "composited_transparent_artists": composited,
                                "rasterized_transparent_artists": export_info.get(
                                    "rasterized_transparent_artists", 0),
                                "raster_image_present": info.get("raster_image", False),
                                "raster_evidence": info.get("raster_evidence", []),
                                "fill_alpha_values": fill_alphas,
                                "partial_fill_alpha_present": partial_fill_alpha}
            add("transparency", "preserve" if req["preserve_transparency"] else "flatten", measured, alpha_ok)

        if req["min_line_width"] is not None:
            file_widths = info.get("line_widths", [])
            measured_width = min(file_widths) if file_widths else source["min_source_line_width"]
            measured = {"minimum_pt": measured_width,
                        "source": "file graphics operators" if file_widths else "figure artists (raster has no exact line-width tag)"}
            add("minimum_line_width_pt", req["min_line_width"], measured,
                measured_width is not None and measured_width + 0.001 >= req["min_line_width"])
        required_size = {"max_bytes": req["max_bytes"]} if req["max_bytes"] is not None else "nonempty"
        add("file_size", required_size, {"bytes": actual_size},
            actual_size > 0 and (req["max_bytes"] is None or actual_size <= req["max_bytes"]))
        if report["render"].get("status") == "failed":
            add("external_render", True, report["render"], False)
        elif report["render"].get("edge"):
            edge = report["render"]["edge"]
            add("rendered_edge_clearance", True, edge, edge["edge_content_pixels"] == 0)
        write_report(output_dir, report)
        exit_code = 0 if report["all_pass"] else 2
    except Exception as exc:
        add("execution", "successful export and inspection", f"{type(exc).__name__}: {exc}", False)
        write_report(output_dir, report)
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        exit_code = 1
    finally:
        if fig is not None:
            plt.close(fig)

    if case_mode:
        try:
            finalize_result(case, case_path, result_path, output_dir, report, exit_code, argv, output)
        except Exception as exc:
            print(f"Result contract finalization failed: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
    return exit_code


if __name__ == "__main__":
    sys.exit(main(sys.argv))
