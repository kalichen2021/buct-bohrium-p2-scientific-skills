#!/usr/bin/env python3
"""Target-only PPTX editing with stdlib ZIP/OOXML; no Office/COM/python-pptx."""
import copy
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import platform
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
import xml.etree.ElementTree as ET

P = "http://schemas.openxmlformats.org/presentationml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PR = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
NS = {"p": P, "a": A, "r": R, "pr": PR, "ct": CT}
for prefix, uri in (("p", P), ("a", A), ("r", R)):
    ET.register_namespace(prefix, uri)
SHAPE_TAGS = {f"{{{P}}}{x}" for x in ("sp", "pic", "graphicFrame", "cxnSp", "grpSp")}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def file_sha(path):
    return sha(Path(path).read_bytes())


def save_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def xml_bytes(root):
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def rels_name(part):
    return posixpath.join(posixpath.dirname(part), "_rels", posixpath.basename(part) + ".rels")


def resolve_target(source_part, target):
    if target.startswith("/"):
        return posixpath.normpath(target.lstrip("/"))
    return posixpath.normpath(posixpath.join(posixpath.dirname(source_part), target))


def relationships(parts, part):
    name = rels_name(part)
    if name not in parts:
        return name, None, []
    root = ET.fromstring(parts[name])
    rels = list(root.findall(f"{{{PR}}}Relationship"))
    return name, root, rels


def slide_order(parts):
    pres = "ppt/presentation.xml"
    root = ET.fromstring(parts[pres])
    _, _, rels = relationships(parts, pres)
    targets = {x.get("Id"): x.get("Target") for x in rels}
    pages = []
    for node in root.findall(f".//{{{P}}}sldId"):
        rid = node.get(f"{{{R}}}id")
        if rid not in targets:
            raise ValueError(f"Missing presentation relationship {rid}")
        pages.append(resolve_target(pres, targets[rid]))
    if not pages:
        raise ValueError("No slides in presentation.xml")
    return pages


def notes_for(parts, slide_part):
    _, _, rels = relationships(parts, slide_part)
    for rel in rels:
        if (rel.get("Type") or "").endswith("/notesSlide"):
            return resolve_target(slide_part, rel.get("Target"))
    return None


def shape_name(node):
    prop = node.find(f".//{{{P}}}cNvPr")
    return prop.get("name") if prop is not None else None


def direct_shape(root, name):
    tree = root.find(f".//{{{P}}}spTree")
    if tree is None:
        raise ValueError("Slide has no shape tree")
    matches = [x for x in list(tree) if x.tag in SHAPE_TAGS and shape_name(x) == name]
    if len(matches) != 1:
        raise ValueError(f"Shape {name!r}: expected one direct shape, found {len(matches)}")
    return tree, matches[0]


def text_of(node):
    if node is None:
        return None
    return "\n".join("".join(t.text or "" for t in p.findall(f".//{{{A}}}t"))
                     for p in node.findall(f".//{{{A}}}p"))


def set_text(shape, value):
    tx = shape.find(f".//{{{P}}}txBody")
    if tx is None:
        raise ValueError("Selected shape has no text body")
    old_paras = tx.findall(f"{{{A}}}p")
    first_rpr = shape.find(f".//{{{A}}}r/{{{A}}}rPr")
    last_end = shape.find(f".//{{{A}}}endParaRPr")
    for para in old_paras:
        tx.remove(para)
    for line in str(value).replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        para = ET.Element(f"{{{A}}}p")
        run = ET.SubElement(para, f"{{{A}}}r")
        if first_rpr is not None:
            run.append(copy.deepcopy(first_rpr))
        t = ET.SubElement(run, f"{{{A}}}t")
        t.text = line
        if line.startswith(" ") or line.endswith(" "):
            t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        if last_end is not None:
            para.append(copy.deepcopy(last_end))
        tx.append(para)


def package(parts, infos, destination):
    destination = Path(destination)
    with zipfile.ZipFile(destination, "w") as z:
        for info in infos:
            z.writestr(info, parts[info.filename])
        existing = {x.filename for x in infos}
        for name in sorted(set(parts) - existing):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            z.writestr(info, parts[name])
    with zipfile.ZipFile(destination) as z:
        bad = z.testzip()
        if bad:
            raise ValueError(f"CRC failure in {bad}")
        for name in z.namelist():
            if name.endswith((".xml", ".rels")):
                ET.fromstring(z.read(name))


def page_snapshot(parts, pages):
    rows = []
    for index, part in enumerate(pages, 1):
        root = ET.fromstring(parts[part])
        tree = root.find(f".//{{{P}}}spTree")
        structure = []
        for node in list(tree):
            if node.tag not in SHAPE_TAGS:
                continue
            prop = node.find(f".//{{{P}}}cNvPr")
            structure.append({"kind": node.tag.split("}", 1)[-1],
                              "id": prop.get("id") if prop is not None else None,
                              "name": prop.get("name") if prop is not None else None})
        rel_name = rels_name(part)
        notes = notes_for(parts, part)
        notes_root = ET.fromstring(parts[notes]) if notes else None
        notes_rel = rels_name(notes) if notes and rels_name(notes) in parts else None
        rows.append({"slide": index, "slide_part": part, "slide_sha256": sha(parts[part]),
                     "structure": structure,
                     "slide_rels_sha256": sha(parts[rel_name]) if rel_name in parts else None,
                     "notes_part": notes, "notes_sha256": sha(parts[notes]) if notes else None,
                     "notes_rels_sha256": sha(parts[notes_rel]) if notes_rel else None,
                     "text": {shape_name(x): text_of(x) for x in list(tree) if x.tag in SHAPE_TAGS},
                     "notes": text_of(notes_root)})
    return rows


def validate_inherited_evidence(spec, pages, targets):
    supplied = spec.get("page_evidence", [])
    if not isinstance(supplied, list):
        raise ValueError("page_evidence must be a list of per-page source records")
    inherited = {}
    for entry in supplied:
        page = int(entry.get("slide", 0))
        if page in inherited or page < 1 or page > len(pages):
            raise ValueError(f"Invalid or duplicate page_evidence slide: {page}")
        inherited[page] = entry
    for page in range(1, len(pages) + 1):
        if page not in targets:
            source = (inherited.get(page) or {}).get("source") or {}
            if not source.get("paper") or not source.get("locator"):
                raise ValueError(f"page_evidence for unchanged slide {page} requires source.paper and source.locator")
    return inherited


def build_page_evidence_map(spec, pages, targets, changes, before, after):
    """Return one source-bound record per presentation page, including controls."""
    inherited = validate_inherited_evidence(spec, pages, targets)
    rows = []
    for index, part in enumerate(pages, 1):
        page_changes = [x for x in changes if x["slide"] == index]
        if index in targets:
            claims = [{"shape": x["shape"], "text": x["after"], "source": x["source"]}
                      for x in page_changes if x["type"] == "set_text"]
            figures = [{k: x[k] for k in ("shape", "figure_number", "caption", "image_sha256",
                                           "media_part", "source")}
                       for x in page_changes if x["type"] == "insert_figure"]
            notes = [{"text": x["after"], "source": x["source"]}
                     for x in page_changes if x["type"] == "set_notes"]
            sources = []
            for change in page_changes:
                source = change.get("source")
                if source and source not in sources:
                    sources.append(source)
            rows.append({"slide": index, "slide_part": part, "status": "edited", "target": True,
                         "claims": claims, "figure": figures, "notes": notes,
                         "sources": sources, "locators": copy.deepcopy(sources)})
            continue
        entry = inherited.get(index)
        source = (entry or {}).get("source") or {}
        if not source.get("paper") or not source.get("locator"):
            raise ValueError(f"page_evidence for unchanged slide {index} requires source.paper and source.locator")
        a, b = before[index - 1], after[index - 1]
        unchanged = a == b
        if not unchanged:
            raise ValueError(f"Cannot mark changed non-target slide {index} unchanged")
        rows.append({"slide": index, "slide_part": part, "status": "unchanged", "target": False,
                     "unchanged": True, "source": copy.deepcopy(source),
                     "claims": copy.deepcopy(entry.get("claims", [])),
                     "figure": copy.deepcopy(entry.get("figure", [])),
                     "notes": copy.deepcopy(entry.get("notes")),
                     "locators": [copy.deepcopy(source)],
                     "protection": {"slide_sha256": a["slide_sha256"],
                                    "slide_rels_sha256": a["slide_rels_sha256"],
                                    "notes_sha256": a["notes_sha256"],
                                    "notes_rels_sha256": a["notes_rels_sha256"],
                                    "before_after_identical": True}})
    return rows


def add_figure(parts, infos, slide_part, op):
    image = Path(op["image"]).expanduser().resolve()
    ext = image.suffix.lower()
    mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}.get(ext)
    if not image.is_file() or not mime:
        raise ValueError("Figure must be an existing PNG/JPEG file")
    image_data = image.read_bytes()
    if ext == ".png" and not image_data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Figure has PNG extension but not a PNG signature")
    if mime == "image/jpeg" and not image_data.startswith(b"\xff\xd8"):
        raise ValueError("Figure has JPEG extension but not a JPEG signature")
    root = ET.fromstring(parts[slide_part])
    if any(shape_name(x) == op["shape"] for x in root.findall(f".//{{{P}}}spTree/*")):
        raise ValueError(f"Shape name already exists: {op['shape']}")
    ids = [int(x.get("id")) for x in root.findall(f".//{{{P}}}cNvPr") if (x.get("id") or "").isdigit()]
    rel_name, rel_root, rels = relationships(parts, slide_part)
    if rel_root is None:
        rel_root = ET.Element(f"{{{PR}}}Relationships")
        rels = []
    rid_nums = [int(m.group(1)) for x in rels if (m := re.fullmatch(r"rId(\d+)", x.get("Id") or ""))]
    rid = f"rId{max(rid_nums, default=0) + 1}"
    media_nums = []
    for name in parts:
        if m := re.fullmatch(r"ppt/media/image(\d+)" + re.escape(ext), name):
            media_nums.append(int(m.group(1)))
    media = f"ppt/media/image{max(media_nums, default=0) + 1}{ext}"
    while media in parts:
        media = f"ppt/media/image{max(media_nums, default=0) + 2}{ext}"
    ET.SubElement(rel_root, f"{{{PR}}}Relationship", {
        "Id": rid, "Type": R + "/image", "Target": "../media/" + posixpath.basename(media)})
    pic = ET.Element(f"{{{P}}}pic")
    nv = ET.SubElement(pic, f"{{{P}}}nvPicPr")
    ET.SubElement(nv, f"{{{P}}}cNvPr", {"id": str(max(ids, default=0) + 1), "name": op["shape"],
        "descr": f"{op['figure_number']}: {op['caption']} | Source: {op['source']['locator']}"})
    cnvp = ET.SubElement(nv, f"{{{P}}}cNvPicPr")
    ET.SubElement(cnvp, f"{{{A}}}picLocks", {"noChangeAspect": "1"})
    ET.SubElement(nv, f"{{{P}}}nvPr")
    fill = ET.SubElement(pic, f"{{{P}}}blipFill")
    ET.SubElement(fill, f"{{{A}}}blip", {f"{{{R}}}embed": rid})
    stretch = ET.SubElement(fill, f"{{{A}}}stretch")
    ET.SubElement(stretch, f"{{{A}}}fillRect")
    sppr = ET.SubElement(pic, f"{{{P}}}spPr")
    xfrm = ET.SubElement(sppr, f"{{{A}}}xfrm")
    coords = {k: int(op[k]) for k in ("x", "y", "cx", "cy")}
    if min(coords.values()) < 0 or coords["cx"] == 0 or coords["cy"] == 0:
        raise ValueError("Figure x/y/cx/cy must be nonnegative EMU; cx/cy positive")
    ET.SubElement(xfrm, f"{{{A}}}off", {"x": str(coords["x"]), "y": str(coords["y"])})
    ET.SubElement(xfrm, f"{{{A}}}ext", {"cx": str(coords["cx"]), "cy": str(coords["cy"])})
    geom = ET.SubElement(sppr, f"{{{A}}}prstGeom", {"prst": "rect"})
    ET.SubElement(geom, f"{{{A}}}avLst")
    root.find(f".//{{{P}}}spTree").append(pic)
    parts[slide_part] = xml_bytes(root)
    parts[rel_name] = xml_bytes(rel_root)
    parts[media] = image_data
    types = ET.fromstring(parts["[Content_Types].xml"])
    if not any((x.get("Extension") or "").lower() == ext[1:] for x in types.findall(f"{{{CT}}}Default")):
        ET.SubElement(types, f"{{{CT}}}Default", {"Extension": ext[1:], "ContentType": mime})
        parts["[Content_Types].xml"] = xml_bytes(types)
    return str(image), media, sha(image_data), rid


def render_all(out, decks, expected_pages):
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    pdftoppm = shutil.which("pdftoppm")
    exports, commands = {}, []
    for name, deck in decks.items():
        exports[name] = {"pptx": str(deck), "pptx_sha256": file_sha(deck),
                         "renderer": "soffice" if soffice else None,
                         "programmatic_export_passed": False, "visual_review": "not_run"}
    if not soffice:
        for row in exports.values():
            row["error"] = "No soffice/libreoffice renderer on PATH; PPTX is delivered without fabricated previews."
        return exports, commands, "No soffice/libreoffice renderer on PATH; portable export is unavailable and status remains partial."
    for name, deck in decks.items():
        row = exports[name]
        try:
            with tempfile.TemporaryDirectory(prefix="pptx-render-", dir=out) as tmp:
                cmd = [soffice, "--headless", f"-env:UserInstallation={Path(tmp).as_uri()}",
                       "--convert-to", "pdf:impress_pdf_Export", "--outdir", tmp, str(deck)]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
                commands.append({"purpose": f"{name} PDF", "command": cmd, "exit_code": proc.returncode,
                                 "stdout": proc.stdout, "stderr": proc.stderr})
                made = Path(tmp) / (Path(deck).stem + ".pdf")
                if proc.returncode or not made.is_file() or made.stat().st_size == 0:
                    raise RuntimeError(f"soffice PDF export failed (exit {proc.returncode})")
                pdf = out / f"{name}.pdf"
                shutil.copyfile(made, pdf)
                row.update({"pdf": str(pdf), "pdf_bytes": pdf.stat().st_size,
                            "pdf_sha256": file_sha(pdf)})
                if not pdftoppm:
                    raise RuntimeError("PDF succeeded; pdftoppm unavailable, so no PNG preview claimed")
                png_dir = out / f"{name}_png"
                png_dir.mkdir(exist_ok=True)
                cmd = [pdftoppm, "-png", "-r", "120", str(pdf), str(png_dir / "slide")]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
                commands.append({"purpose": f"{name} PNG", "command": cmd, "exit_code": proc.returncode,
                                 "stdout": proc.stdout, "stderr": proc.stderr})
                pngs = sorted(png_dir.glob("slide-*.png"), key=lambda p: int(re.search(r"(\d+)$", p.stem).group(1)))
                if proc.returncode or len(pngs) != expected_pages or any(p.stat().st_size == 0 for p in pngs):
                    raise RuntimeError(f"PNG export failed or page count differs: {len(pngs)} vs {expected_pages}")
                row.update({"pngs": [str(p) for p in pngs],
                            "png_records": [{"path": str(p), "sha256": file_sha(p)} for p in pngs],
                            "programmatic_export_passed": True, "visual_review": "pending"})
        except Exception as exc:
            row["error"] = str(exc)
            row["visual_review"] = "not_run"
    passed = all(x["programmatic_export_passed"] for x in exports.values())
    return exports, commands, None if passed else "One or more real exports failed or PNG rendering was unavailable."


def apply_visual_review(exports, plan_path, review_value):
    """Apply an actual inspection record; exports alone never imply visual success."""
    if not review_value:
        return "Visual review was not supplied; status remains partial even when programmatic exports pass."
    review_path = Path(review_value).expanduser()
    if not review_path.is_absolute():
        review_path = Path(plan_path).parent / review_path
    review = json.loads(review_path.resolve().read_text(encoding="utf-8"))
    if not review.get("reviewer") or not review.get("inspection_method") or not review.get("inspected_at"):
        raise ValueError("visual_review_file requires reviewer, inspection_method and inspected_at")
    versions = review.get("versions") or {}
    for name, row in exports.items():
        if not row.get("programmatic_export_passed"):
            row["visual_review"] = "not_run"
            continue
        inspected = (versions.get(name) or {}).get("slides") or []
        expected = row.get("png_records") or []
        problems = []
        reviewed_pages = [int(x.get("slide", 0)) for x in inspected]
        if len(inspected) != len(expected) or sorted(reviewed_pages) != list(range(1, len(expected) + 1)):
            problems.append(f"reviewed pages {sorted(reviewed_pages)} do not match 1..{len(expected)}")
        for page, record in enumerate(expected, 1):
            actual = next((x for x in inspected if int(x.get("slide", 0)) == page), None)
            if not actual:
                problems.append(f"slide {page}: missing inspection")
                continue
            observed = Path(actual.get("png", "")).expanduser()
            if not observed.is_absolute():
                observed = review_path.parent / observed
            if observed.resolve() != Path(record["path"]).resolve():
                problems.append(f"slide {page}: reviewed PNG differs from exported PNG")
            if actual.get("sha256") != record["sha256"] or file_sha(record["path"]) != record["sha256"]:
                problems.append(f"slide {page}: reviewed PNG hash mismatch")
            if actual.get("pass") is not True or not actual.get("observation"):
                problems.append(f"slide {page}: no explicit passed observation")
        row["visual_review"] = "passed" if not problems else "failed"
        row["visual_review_record"] = str(review_path.resolve())
        if problems:
            row["visual_review_problems"] = problems
    if all(x.get("visual_review") == "passed" for x in exports.values()):
        return None
    return "Real PDF/PNG export and explicit passed inspection of every page are both required for success."


def main(plan_path):
    plan_path = Path(plan_path).resolve()
    spec = json.loads(plan_path.read_text(encoding="utf-8"))
    out = Path(spec["output_dir"]).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    (out / "versions").mkdir(exist_ok=True)
    result = dict(spec.get("output_contract", spec.get("result_fields", {})))
    if "case_id" not in result:
        raise ValueError("Plan output_contract must materialize every case output_contract field, including case_id")
    result["case_id"] = spec["case_id"]
    started = dt.datetime.now(dt.timezone.utc).isoformat()
    run = {"command": [sys.executable, str(Path(__file__).resolve()), str(plan_path)],
           "cwd": os.getcwd(), "python": sys.version, "platform": platform.platform(),
           "plan_sha256": file_sha(plan_path), "started_utc": started, "subprocesses": []}
    v0 = out / "versions" / "v0-start.pptx"
    v1 = out / "versions" / "v1-edited.pptx"
    v2 = out / "versions" / "v2-rollback.pptx"
    shutil.copyfile(Path(spec["input_pptx"]).expanduser().resolve(), v0)
    result.update({"status": "failed", "uncertainty": list(spec.get("uncertainty", []))})
    try:
        with zipfile.ZipFile(v0) as z:
            infos = z.infolist()
            if len({x.filename for x in infos}) != len(infos):
                raise ValueError("Duplicate ZIP entry names are unsupported")
            original = {x.filename: z.read(x.filename) for x in infos}
        parts = dict(original)
        pages = slide_order(parts)
        targets = [int(x) for x in spec["target_slides"]]
        if not targets or len(set(targets)) != len(targets) or any(x < 1 or x > len(pages) for x in targets):
            raise ValueError("target_slides must be unique, valid 1-based presentation page numbers")
        validate_inherited_evidence(spec, pages, targets)
        before = page_snapshot(parts, pages)
        changes = []
        for op in spec["operations"]:
            page = int(op["slide"])
            if page not in targets:
                raise ValueError(f"Operation outside target_slides: slide {page}")
            kind = op["type"]
            if kind in ("set_text", "set_notes", "insert_figure"):
                source = op.get("source") or {}
                if not source.get("paper") or not source.get("locator"):
                    raise ValueError(f"{kind} requires source.paper and source.locator")
            change = {"slide": page, "type": kind, "reason": op.get("reason"), "source": op.get("source")}
            slide_part = pages[page - 1]
            if kind == "set_text":
                root = ET.fromstring(parts[slide_part])
                _, shape = direct_shape(root, op["shape"])
                change.update({"shape": op["shape"], "before": text_of(shape), "after": op["text"]})
                set_text(shape, op["text"])
                parts[slide_part] = xml_bytes(root)
            elif kind == "delete_shape":
                root = ET.fromstring(parts[slide_part])
                tree, shape = direct_shape(root, op["shape"])
                change.update({"shape": op["shape"], "before": text_of(shape), "after": None})
                tree.remove(shape)
                parts[slide_part] = xml_bytes(root)
            elif kind == "insert_figure":
                if not all(op.get(k) for k in ("shape", "figure_number", "caption")):
                    raise ValueError("insert_figure requires shape, figure_number and caption")
                image, media, digest, rid = add_figure(parts, infos, slide_part, op)
                change.update({"shape": op["shape"], "figure_number": op["figure_number"],
                               "caption": op["caption"], "image": image, "image_sha256": digest,
                               "media_part": media, "relationship_id": rid,
                               "after": "original source image inserted without redrawing"})
            elif kind == "set_notes":
                notes = notes_for(parts, slide_part)
                if not notes:
                    raise ValueError(f"Slide {page} has no existing notes part; refusing to synthesize one")
                root = ET.fromstring(parts[notes])
                bodies = [x for x in root.findall(f".//{{{P}}}sp")
                          if x.find(f".//{{{P}}}ph[@type='body']") is not None]
                if len(bodies) != 1:
                    raise ValueError(f"Slide {page}: expected one notes body, found {len(bodies)}")
                change.update({"before": text_of(bodies[0]), "after": op["text"]})
                set_text(bodies[0], op["text"])
                parts[notes] = xml_bytes(root)
            else:
                raise ValueError(f"Unsupported operation: {kind}")
            changes.append(change)
        temp = out / "versions" / ".v1-editing.tmp.pptx"
        package(parts, infos, temp)
        temp.replace(v1)
        shutil.copyfile(v1, out / "working.pptx")
        with zipfile.ZipFile(v1) as z:
            edited_parts = {x.filename: z.read(x.filename) for x in z.infolist()}
        after = page_snapshot(edited_parts, pages)
        if len(after) != len(before):
            raise ValueError("Slide count changed")
        non_target, protected_errors = [], []
        allowed = {"[Content_Types].xml"}
        for page in targets:
            part = pages[page - 1]
            allowed.update((part, rels_name(part)))
            notes = notes_for(original, part)
            if notes:
                allowed.update((notes, rels_name(notes)))
        for i, (a, b) in enumerate(zip(before, after), 1):
            if i in targets:
                continue
            same = all(a[k] == b[k] for k in ("slide_part", "slide_sha256", "structure", "slide_rels_sha256",
                                              "notes_part", "notes_sha256", "notes_rels_sha256", "text", "notes"))
            non_target.append({"slide": i, "unchanged": same, "before": a, "after": b})
            if not same:
                protected_errors.append(f"slide {i}")
        for name, data in original.items():
            if name not in allowed and edited_parts.get(name) != data:
                protected_errors.append(name)
        unexpected_new = set(edited_parts) - set(original)
        if any(not x.startswith("ppt/media/") for x in unexpected_new):
            protected_errors.extend(sorted(unexpected_new - {x for x in unexpected_new if x.startswith("ppt/media/")}))
        if protected_errors:
            raise ValueError("Protected non-target/package parts changed: " + ", ".join(protected_errors))
        diffs = [{"slide": i, "changed": a != b, "target": i in targets, "before": a, "after": b}
                 for i, (a, b) in enumerate(zip(before, after), 1)]
        evidence = build_page_evidence_map(spec, pages, targets, changes, before, after)
        shutil.copyfile(v0, v2)
        if file_sha(v2) != file_sha(v0):
            raise ValueError("Rollback is not byte-identical to v0")
        versions = [
            {"version": "v0", "path": str(v0), "sha256": file_sha(v0), "parent": None, "role": "protected starting copy"},
            {"version": "v1", "path": str(v1), "sha256": file_sha(v1), "parent": "v0", "role": "target-only edit", "changes": changes},
            {"version": "v2", "path": str(v2), "sha256": file_sha(v2), "parent": "v1", "restored_from": "v0",
             "role": "verified rollback", "byte_identical_to_v0": True}]
        save_json(out / "page_diff.json", diffs)
        save_json(out / "non_target_comparison.json", non_target)
        save_json(out / "versions.json", versions)
        exports, commands, render_problem = render_all(out, {"start": v0, "edited": v1, "rollback": v2}, len(pages))
        visual_problem = apply_visual_review(exports, plan_path, spec.get("visual_review_file"))
        run["subprocesses"] = commands
        save_json(out / "export_checks.json", exports)
        result.update({"status": "success" if not render_problem and not visual_problem else "partial",
                       "editable_presentation": str(v1), "page_evidence_map": evidence,
                       "render_version_record": {"versions": versions, "exports": exports,
                           "visual_review_file": spec.get("visual_review_file"),
                           "page_diff": "page_diff.json", "non_target_comparison": "non_target_comparison.json"},
                       "changes": changes, "versions": versions, "page_diff": diffs,
                       "non_target_check": {"passed": True, "protected_package_parts_unchanged": True, "slides": non_target},
                       "render_check": exports,
                       "artifacts": {"start": str(v0), "edited": str(v1), "rollback": str(v2),
                           "result": "result.json", "versions": "versions.json", "page_diff": "page_diff.json",
                           "non_target_comparison": "non_target_comparison.json", "export_checks": "export_checks.json"}})
        uncertainty = list(result.get("uncertainty") or [])
        if render_problem:
            uncertainty.append(render_problem)
        if visual_problem:
            uncertainty.append(visual_problem)
        result["uncertainty"] = uncertainty
        run.update({"finished_utc": dt.datetime.now(dt.timezone.utc).isoformat(), "exit_code": 0})
        result["run"] = run
        save_json(out / "result.json", result)
        save_json(out / "run_log.json", run)
        print(f"result={out / 'result.json'}")
        print("process_exit=0; status=" + result["status"])
        return 0
    except Exception as exc:
        result["status"] = "failed"
        result["error"] = str(exc)
        result["artifacts"] = {"protected_start": str(v0)}
        result["uncertainty"] = list(result.get("uncertainty") or []) + ["Edit/validation failed; protected v0 is available."]
        run.update({"finished_utc": dt.datetime.now(dt.timezone.utc).isoformat(), "exit_code": 1})
        result["run"] = run
        save_json(out / "result.json", result)
        save_json(out / "run_log.json", run)
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("Usage: python pptx_local_edit.py edit_plan.json", file=sys.stderr)
        sys.exit(64)
    sys.exit(main(sys.argv[1]))
