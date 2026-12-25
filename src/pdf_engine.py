"""Local PDF engine. The native app exchanges newline-delimited JSON over pipes."""
from __future__ import annotations

import json
import errno
import os
import re
import signal
import sys
import tempfile
import unicodedata
from contextlib import contextmanager
from itertools import chain
from pathlib import Path

import pymupdf as fitz


class Cancelled(Exception):
    pass


def cancel(*_):
    raise Cancelled()


def emit(event: str, **values):
    print(json.dumps(dict(event=event, **values), ensure_ascii=False), flush=True)


def parse_pages(value: str, count: int) -> list[int]:
    if not value.strip():
        return list(range(count))
    pages: set[int] = set()
    for token in value.replace("，", ",").replace("、", ",").split(","):
        token = token.strip()
        if re.fullmatch(r"\d+", token):
            lo = hi = int(token)
        elif re.fullmatch(r"\d*\s*-\s*\d*", token) and token != "-":
            left, right = token.split("-")
            lo, hi = int(left.strip() or 1), int(right.strip() or count)
        else:
            raise ValueError("対象ページは「1-5,8,12-」の形式で指定してください。")
        if lo < 1 or hi < lo or hi > count:
            raise ValueError(f"対象ページが範囲外です。このPDFは{count}ページです。")
        pages.update(range(lo - 1, hi))
    return sorted(pages)


def validate(req: dict) -> dict:
    req = dict(req)
    if req.get("operation") not in ("split", "extract"):
        raise ValueError("処理の種類が正しくありません。")
    if not isinstance(req.get("inputs"), list) or not req["inputs"]:
        raise ValueError("PDFまたはフォルダを追加してください。")
    default_mode = "beside" if req["operation"] == "split" else "subfolder"
    req.setdefault("output_mode", "custom" if req.get("output_dir") else default_mode)
    if req["output_mode"] not in ("beside", "subfolder", "custom"):
        raise ValueError("保存場所が正しくありません。")
    if (req["output_mode"] == "custom") != bool(req.get("output_dir")):
        raise ValueError("保存場所と保存先フォルダの指定を確認してください。")
    req.setdefault("suffix", "_単頁" if req["operation"] == "split" else "_extract")
    suffix = req["suffix"].strip()
    if not suffix or len(suffix) > 80 or any(c in suffix for c in '/:\\') or any(ord(c) < 32 for c in suffix):
        raise ValueError("ファイル名の末尾は1〜80文字で、 / : \\ を含めず指定してください。")
    req["suffix"] = suffix
    if req.get("existing", "rename") not in ("rename", "skip", "overwrite"):
        raise ValueError("既存ファイルの扱いが正しくありません。")
    if req.get("order", "L") not in ("L", "R"):
        raise ValueError("ページ順が正しくありません。")
    if req.get("mode", "keep") not in ("keep", "flatten"):
        raise ValueError("注釈の保存方法が正しくありません。")
    if req.get("spanning", "both") not in ("both", "left", "right", "drop"):
        raise ValueError("境界をまたぐ注釈の扱いが正しくありません。")
    if req.get("filter", "all") not in ("all", "text", "ink"):
        raise ValueError("注釈の判定条件が正しくありません。")
    req["ratio"] = float(req.get("ratio", 50))
    req["dpi"] = int(req.get("dpi", 144))
    req["context"] = int(req.get("context", 0))
    if not 10 <= req["ratio"] <= 90:
        raise ValueError("分割位置は10〜90%で指定してください。")
    if not 72 <= req["dpi"] <= 600:
        raise ValueError("解像度は72〜600 dpiで指定してください。")
    if not 0 <= req["context"] <= 5:
        raise ValueError("前後の追加ページ数は0〜5で指定してください。")
    return req


def is_within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def collect(req: dict) -> list[tuple[Path, Path]]:
    """Snapshot inputs before writing. Never recursively pick up our output folders."""
    output = Path(req["output_dir"]).expanduser().resolve() if req.get("output_dir") else None
    beside = req["output_mode"] == "beside"
    output_suffix = re.compile(re.escape(unicodedata.normalize("NFC", req["suffix"])) + r"(?: \(\d+\))?$")
    roots = list(dict.fromkeys(Path(s).expanduser().resolve() for s in req["inputs"]))
    label = "分割PDF" if req["operation"] == "split" else "注釈抽出PDF"
    entries: list[tuple[Path, Path]] = []
    seen: set[Path] = set()
    for root in roots:
        if not root.exists():
            emit("result", status="error", input=str(root), message="ファイルまたはフォルダが見つかりません。")
            continue
        if root.is_file():
            if root.suffix.lower() != ".pdf":
                emit("result", status="error", input=str(root), message="PDFファイルを指定してください。")
                continue
            candidates = [root]
            base = root.parent
        elif root.is_dir():
            candidates = []
            base = root
            for parent, dirs, files in os.walk(root, followlinks=False):
                parent_path = Path(parent)
                dirs[:] = sorted(d for d in dirs if not d.startswith(".")
                                  and d not in ("分割PDF", "注釈抽出PDF")
                                  and not (output and output != root and is_within((parent_path / d).resolve(), output)))
                for name in sorted(files):
                    if name.startswith(".") or not name.lower().endswith(".pdf"):
                        continue
                    # Ignore previous results during folder scans, including numbered copies.
                    if (beside or output == root) and output_suffix.search(unicodedata.normalize("NFC", Path(name).stem)):
                        continue
                    candidates.append(parent_path / name)
                if not req.get("recursive", False):
                    break
            if not candidates:
                emit("result", status="skip", input=str(root), message="対象のPDFがありません。下位フォルダは設定で含められます。")
        else:
            emit("result", status="error", input=str(root), message="通常のファイルまたはフォルダを指定してください。")
            continue
        for path in sorted(candidates):
            source = path.resolve()
            if source in seen:
                continue
            seen.add(source)
            relative = path.relative_to(base)
            if beside:
                dest_dir = path.parent
            elif output:
                # Multiple folder drops retain the root name to reduce name collisions.
                dest_dir = output / root.name / relative.parent if root.is_dir() and len(roots) > 1 else output / relative.parent
            else:
                dest_dir = base / label / relative.parent
            entries.append((source, dest_dir / (path.stem + req["suffix"] + ".pdf")))
    return entries


def side_matches(rect: fitz.Rect, middle: float, side: str, policy: str) -> bool:
    if rect.x1 <= middle:
        return side == "L"
    if rect.x0 >= middle:
        return side == "R"
    return policy == "both" or policy == {"L": "left", "R": "right"}[side]


def comment_refs(page: fitz.Page) -> list[tuple[int, int, str]]:
    # insert_pdf copies markup in Annots order. Links and widgets are handled
    # separately, and popup windows are not comments in their own right.
    skip = (fitz.PDF_ANNOT_LINK, fitz.PDF_ANNOT_WIDGET, fitz.PDF_ANNOT_POPUP)
    return [entry for entry in page.annot_xrefs() if entry[1] not in skip]


class PageComments:
    """Keep reply chains together while a source page is copied and cropped."""

    def __init__(self, page: fitz.Page):
        self.source = page.parent
        self.items = comment_refs(page)
        self.links: dict[int, str] = {}
        self.roots: dict[int, int] = {}
        self.error = f"{page.number + 1}ページ目のコメントと返信の対応を確認できません。"
        for xref, _, _ in self.items:
            kind, value = self.source.xref_get_key(xref, "IRT")
            if kind == "xref":
                self.links[xref] = value
            elif kind != "null":
                raise ValueError(self.error)
        if not self.links:
            return

        # Walk each chain once, including replies listed before their parent.
        # Keep the original reference strings (including generation numbers).
        self.roots = {x: x for x, _, _ in self.items if x not in self.links}
        for child in self.links:
            path = set()
            while child not in self.roots:
                if child in path or child not in self.links:
                    raise ValueError(self.error)
                path.add(child)
                child = int(self.links[child].split()[0])
            for reply in path:
                self.roots[reply] = self.roots[child]

    @contextmanager
    def copying(self):
        # PyMuPDF skips any annotation with /IRT. Temporarily detach just that
        # reference in memory so it copies the complete, original annotation.
        try:
            for ref in self.links:
                self.source.xref_set_key(ref, "IRT", "null")
            yield
        finally:
            for ref, value in self.links.items():
                self.source.xref_set_key(ref, "IRT", value)

    def finish(self, dest: fitz.Page, side: str | None = None, middle: float = 0, policy: str = "both") -> None:
        if not self.links and side is None:
            return
        annotations = {a.xref: a for a in dest.annots() or ()}
        keep = set(annotations)
        if side is not None:
            rotation = dest.rotation_matrix
            keep = {x for x, a in annotations.items() if side_matches(a.rect * rotation, middle, side, policy)}

        mapping: dict[int, int] = {}
        if self.links:
            copied = comment_refs(dest)
            # Names can be absent or repeated. Match by array position, and
            # verify type and name before reconnecting any reference.
            if [a[1:] for a in copied] != [a[1:] for a in self.items]:
                raise ValueError(self.error)
            mapping = {old[0]: new[0] for old, new in zip(self.items, copied)}
            if (len(mapping) != len(self.items) or len(annotations) != len(self.items)
                    or set(mapping.values()) != set(annotations)):
                raise ValueError(self.error)
            for child in self.links:
                if mapping[self.roots[child]] in keep:
                    keep.add(mapping[child])
                else:
                    keep.discard(mapping[child])

        # Delete while detached: deleting a parent can cascade to its replies.
        for ref, annot in annotations.items():
            if ref not in keep:
                dest.delete_annot(annot)
        for child, value in self.links.items():
            if mapping[child] in keep:
                parent = mapping[int(value.split()[0])]
                dest.parent.xref_set_key(mapping[child], "IRT", f"{parent} 0 R")


def has_spanning_annotation(page: fitz.Page, middle: float) -> bool:
    rotation = page.rotation_matrix
    for item in chain(page.annots() or (), page.widgets() or ()):
        rect = item.rect * rotation
        if rect.x0 < middle < rect.x1:
            return True
    return False


def copy_with_independent_annotations(out: fitz.Document, src: fitz.Document, index: int) -> None:
    """Add a second copy with its own editable objects but the first copy's page data."""
    first = out[-1].xref
    # A fresh copy map keeps annotation dictionaries and their appearance
    # streams independent. Do not import another copy of the images or fonts.
    with fitz.open() as temp:
        temp.insert_pdf(src, from_page=index, to_page=index, annots=True, widgets=True)
        page = temp[0].xref
        temp.xref_set_key(page, "Resources", "<<>>")
        temp.xref_set_key(page, "Contents", "null")
        out.insert_pdf(temp, annots=True, widgets=True)
    second = out[-1].xref
    for key in ("Resources", "Contents"):
        _, value = out.xref_get_key(first, key)
        out.xref_set_key(second, key, value)


def split_document(src: fitz.Document, req: dict, pages: list[int], progress=lambda *_: None) -> fitz.Document:
    out = fitz.open()
    catalog = src.pdf_catalog()
    form_type, form_ref = src.xref_get_key(catalog, "AcroForm")
    try:
        # PyMuPDF 1.28.2 clears Fields on an indirect AcroForm during the
        # first insert, even when the first page has no widgets. Give it a
        # direct dictionary to copy in memory and restore the original below.
        if form_type == "xref":
            src.xref_set_key(catalog, "AcroForm", src.xref_object(int(form_ref.split()[0])))
        for n, index in enumerate(pages):
            page = src[index]
            comments = PageComments(page)
            visible = page.rect
            last = n == len(pages) - 1
            # Keep PyMuPDF's copy map until the last insertion from this PDF.
            # Each source image, embedded font and content stream is imported once.
            if visible.width <= visible.height and not req.get("split_all", False):
                with comments.copying():
                    out.insert_pdf(src, from_page=index, to_page=index, annots=True, widgets=True, final=last)
                comments.finish(out[-1])
                progress(n + 1, len(pages))
                continue
            middle = visible.width * req.get("ratio", 50) / 100
            rotation = page.rotation_matrix
            inverse = page.derotation_matrix
            crop_origin = page.cropbox.tl
            crops = {"L": fitz.Rect(0, 0, middle, visible.height),
                     "R": fitz.Rect(middle, 0, visible.width, visible.height)}
            sides = ("L", "R") if req.get("order", "L") == "L" else ("R", "L")
            policy = req.get("spanning", "both")
            # A reply on one copy must never point into the other copy.
            independent = bool(comments.links) or (policy == "both" and has_spanning_annotation(page, middle))
            for position, side in enumerate(sides):
                with comments.copying():
                    if position == 1 and independent:
                        copy_with_independent_annotations(out, src, index)
                    else:
                        out.insert_pdf(src, from_page=index, to_page=index, annots=True, widgets=True,
                                       final=last and (position == 1 or independent))
                dest = out[-1]
                # Filter BEFORE cropping. Cropping changes the coordinate origin.
                comments.finish(dest, side, middle, policy)
                for widget in list(dest.widgets() or []):
                    if not side_matches(widget.rect * rotation, middle, side, policy):
                        dest.delete_widget(widget)
                for link in dest.get_links():
                    if not side_matches(link["from"] * rotation, middle, side, policy):
                        dest.delete_link(link)
                # CropBox uses unrotated media coordinates; rect and D&D viewing order use rotated coordinates.
                unrotated = crops[side] * inverse
                crop = fitz.Rect(unrotated.x0 + crop_origin.x, unrotated.y0 + crop_origin.y,
                                 unrotated.x1 + crop_origin.x, unrotated.y1 + crop_origin.y)
                dest.set_cropbox(crop)
            progress(n + 1, len(pages))
        return out
    except BaseException:
        out.close()
        raise
    finally:
        if form_type == "xref":
            src.xref_set_key(catalog, "AcroForm", form_ref)


def has_comment(page: fitz.Page, kind: str) -> bool:
    for annot in page.annots() or []:
        if kind == "all":
            return True
        if kind == "ink" and annot.type[0] == fitz.PDF_ANNOT_INK:
            return True
        if kind == "text":
            content = (annot.info.get("content") or "").strip()
            if not content and annot.type[0] == fitz.PDF_ANNOT_FREE_TEXT:
                content = (annot.get_text("text") or "").strip()
            if content:
                return True
    return False


def extract_document(src: fitz.Document, req: dict, pages: list[int], progress=lambda *_: None):
    matched = []
    for n, index in enumerate(pages):
        if has_comment(src[index], req.get("filter", "all")):
            matched.append(index)
        progress(n + 1, len(pages))
    allowed = set(pages)
    context = req.get("context", 0)
    selected = sorted({j for i in matched for j in range(max(0, i - context), min(len(src), i + context + 1)) if j in allowed})
    out = fitz.open()
    try:
        for index in selected:
            out.insert_pdf(src, from_page=index, to_page=index, annots=True, widgets=True)
        if selected:
            # Preserve the source's displayed page labels, including non-numeric labels.
            out.set_page_labels([{"startpage": n, "prefix": src[index].get_label() or str(index + 1)} for n, index in enumerate(selected)])
        return out, [i + 1 for i in matched], [i + 1 for i in selected]
    except BaseException:
        out.close()
        raise


def flatten_document(src: fitz.Document, dpi: int, progress=lambda *_: None) -> fitz.Document:
    out = fitz.open()
    try:
        for i, page in enumerate(src):
            # Keep memory bounded by rendering and inserting one page at a time.
            pixels = page.rect.width * page.rect.height * (dpi / 72) ** 2
            if pixels > 120_000_000:
                raise ValueError("この用紙サイズでは画像が大きすぎます。解像度を下げてください。")
            pix = page.get_pixmap(dpi=dpi, alpha=False, annots=True)
            new = out.new_page(width=page.rect.width, height=page.rect.height)
            new.insert_image(new.rect, stream=pix.tobytes("png"))
            progress(i + 1, len(src))
        return out
    except BaseException:
        out.close()
        raise


def check_destination(target: Path, policy: str, inputs: set[Path]) -> None:
    # On common Mac volumes, paths such as 資料.PDF and 資料.pdf can name the
    # same file even after resolve(). Check file identity before overwriting.
    if target.resolve() in inputs or (
        policy == "overwrite" and target.exists() and any(target.samefile(path) for path in inputs)
    ):
        raise ValueError("出力先が入力PDFと同じです。保存先またはファイル名の末尾を変更してください。")


def write_atomic(doc: fitz.Document, target: Path, policy: str, inputs: set[Path]) -> Path | None:
    target.parent.mkdir(parents=True, exist_ok=True)
    check_destination(target, policy, {path.resolve() for path in inputs})
    if policy == "skip" and target.exists():
        return None
    fd, tmp_name = tempfile.mkstemp(prefix=".pdf-tools-", suffix=".tmp", dir=target.parent)
    os.close(fd)
    temp = Path(tmp_name)
    try:
        # Remove unused objects without merging editable annotations across pages.
        doc.save(str(temp), garbage=2, deflate=True)
        # Reopen before publishing. An interrupted save must never replace a completed PDF.
        with fitz.open(temp) as checked:
            if len(checked) != len(doc):
                raise ValueError("保存後のPDFの確認に失敗しました。")
        if policy == "overwrite":
            os.replace(temp, target)
            return target
        candidate = target
        number = 2
        while True:
            try:
                # link is exclusive and atomic, so another process cannot be overwritten.
                try:
                    os.link(temp, candidate)
                except OSError as error:
                    if sys.platform != "darwin" or error.errno not in (errno.EPERM, errno.ENOTSUP):
                        raise
                    # Some external volumes do not support hard links. Darwin also
                    # provides an exclusive atomic rename; keep the no-overwrite guarantee.
                    import ctypes
                    libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
                    rename = libc.renamex_np
                    rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
                    rename.restype = ctypes.c_int
                    if rename(os.fsencode(temp), os.fsencode(candidate), 4) != 0:
                        code = ctypes.get_errno()
                        raise OSError(code, os.strerror(code), candidate)
                return candidate
            except FileExistsError:
                if policy == "skip":
                    return None
                candidate = target.with_name(f"{target.stem} ({number}){target.suffix}")
                number += 1
    finally:
        temp.unlink(missing_ok=True)


def process_file(source: Path, target: Path, req: dict, all_inputs: set[Path], file_index: int, total: int):
    all_inputs = {path.resolve() for path in all_inputs}
    policy = req.get("existing", "rename")
    check_destination(target, policy, all_inputs)
    if policy == "skip" and target.exists():
        return dict(status="skip", input=str(source), message="同名の出力があるためスキップしました。")
    with fitz.open(source) as src:
        if not src.is_pdf:
            raise ValueError("PDFとして読み込めませんでした。")
        if src.needs_pass and not src.authenticate(req.get("password", "")):
            raise ValueError("パスワードが必要、またはパスワードが違います。設定欄に入力して再実行してください。")
        if src.is_encrypted or (src.permissions & fitz.PDF_PERM_MODIFY == 0):
            raise ValueError("このPDFには編集制限があります。編集可能なPDFを使用してください。")
        if not len(src):
            raise ValueError("PDFにページがありません。")
        pages = parse_pages(req.get("pages", ""), len(src))
        def progress(current, count, phase="processing"):
            emit("progress", file_index=file_index, total=total, page=current, pages=count,
                 phase=phase, name=source.name)
        result = dict(status="ok", input=str(source))
        if req["operation"] == "split":
            out = split_document(src, req, pages, progress)
        else:
            out, matched, selected = extract_document(src, req, pages, progress)
            result.update(matched=matched, selected=selected)
            if not len(out):
                out.close()
                return dict(status="skip", input=str(source), message="条件に合う注釈がありません。PDFは作成しませんでした。")
        try:
            if req.get("mode", "keep") == "flatten":
                flat = flatten_document(out, req["dpi"], lambda n, count: progress(n, count, "flatten"))
                out.close()
                out = flat
            metadata = dict(src.metadata)
            metadata["producer"] = "PDF Drop Tools / PyMuPDF"
            out.set_metadata(metadata)
            destination = write_atomic(out, target, policy, all_inputs)
            if destination is None:
                return dict(status="skip", input=str(source), message="同名の出力があるためスキップしました。")
            result.update(output=str(destination), page_count=len(out), message=f"{len(out)}ページを保存しました。")
            return result
        finally:
            out.close()


def run(req: dict) -> int:
    req = validate(req)
    entries = collect(req)
    emit("plan", total=len(entries))
    inputs = {p for p, _ in entries}
    for n, (source, target) in enumerate(entries, 1):
        emit("file", index=n, total=len(entries), name=source.name)
        try:
            result = process_file(source, target, req, inputs, n, len(entries))
        except Cancelled:
            raise
        except Exception as error:
            result = dict(status="error", input=str(source), message=str(error))
        emit("result", **result)
    emit("done")
    return 0


def main():
    signal.signal(signal.SIGTERM, cancel)
    signal.signal(signal.SIGINT, cancel)
    try:
        request = json.load(sys.stdin)
        return run(request)
    except Cancelled:
        emit("cancelled", message="中止しました。保存済みのPDFは残っています。")
        return 130
    except Exception as error:
        emit("fatal", message=str(error))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
