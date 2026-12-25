"""Regression tests for PDF reply references, including serialized output."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import pdf_engine as engine


def reply(page, parent, text, point=(20, 20)):
    note = page.add_text_annot(point, text)
    note.set_info(title="確認者", subject="校正", creationDate="D:20260402112233+09'00'")
    note.set_irt_xref(parent.xref)
    page.parent.xref_set_key(note.xref, "RT", "/R")
    return note


def threads(page):
    # Resolve every link against this page alone. A stale source reference or a
    # reference to the opposite copy must not pass this assertion.
    notes = {a.xref: a for a in page.annots()}
    return sorted((a.info["content"], notes[a.irt_xref].info["content"] if a.irt_xref else "")
                  for a in notes.values())


def split(src, **settings):
    with engine.split_document(src, settings, list(range(len(src)))) as out:
        return fitz.open(stream=out.tobytes(garbage=2, deflate=True), filetype="pdf")


class ReplyTests(TestCase):
    def test_multiple_replies_and_nested_reply_follow_parent_not_coordinates(self):
        with fitz.open() as src:
            p = src.new_page(width=800, height=500)
            parent = p.add_text_annot((650, 180), "右の親")
            first = reply(p, parent, "初回")
            reply(p, first, "再返信")
            reply(p, parent, "二通目")
            expected = threads(p)
            for order, index in [("L", 1), ("R", 0)]:
                with self.subTest(order=order), split(src, order=order) as out:
                    self.assertEqual(threads(out[index]), expected)
                    self.assertEqual(threads(out[1 - index]), [])
                    page = out[index]
                    for note in page.annots():
                        if note.irt_xref:
                            self.assertEqual(note.info["title"], "確認者")
                            self.assertEqual(note.info["subject"], "校正")
                            self.assertEqual(note.info["creationDate"], "D:20260402112233+09'00'")
                            self.assertEqual(out.xref_get_key(note.xref, "RT"), ("name", "/R"))
            self.assertEqual(threads(p), expected)

    def test_same_text_no_names_and_replies_before_parent(self):
        with fitz.open() as src:
            p = src.new_page(width=800, height=500)
            early = p.add_text_annot((100, 100), "右宛て")
            left = p.add_text_annot((140, 140), "同じ本文")
            right = p.add_text_annot((620, 140), "同じ本文")
            early.set_irt_xref(right.xref)
            reply(p, left, "左宛て", (720, 190))
            for note in p.annots():
                src.xref_set_key(note.xref, "NM", "null")
            with split(src) as out:
                for side, text in [(0, "左宛て"), (1, "右宛て")]:
                    self.assertEqual(threads(out[side]), sorted([("同じ本文", ""), (text, "同じ本文")]))

    def test_spanning_highlight_and_replies_follow_all_four_policies(self):
        with fitz.open() as src:
            p = src.new_page(width=800, height=500)
            parent = p.add_highlight_annot(fitz.Rect(280, 100, 370, 120))
            parent.set_info(content="指摘")
            child = reply(p, parent, "対応済み", (630, 100))
            src.xref_set_key(child.xref, "State", "(Completed)")
            src.xref_set_key(child.xref, "StateModel", "(Review)")
            expected = threads(p)
            for policy, sides in [("both", {0, 1}), ("left", {0}), ("right", {1}), ("drop", set())]:
                with self.subTest(policy=policy), split(src, ratio=40, spanning=policy) as out:
                    for index, page in enumerate(out):
                        self.assertEqual(threads(page), expected if index in sides else [])
                        if index in sides:
                            note = next(a for a in page.annots() if a.irt_xref)
                            self.assertEqual(out.xref_get_key(note.xref, "State"), ("string", "Completed"))

    def test_both_copies_edit_independently(self):
        with fitz.open() as src:
            p = src.new_page(width=800, height=500)
            parent = p.add_rect_annot((370, 100, 430, 200))
            parent.set_info(content="親")
            reply(p, parent, "返信")
            with split(src) as out:
                first, second = out[0], out[1]
                self.assertTrue({a.xref for a in first.annots()}.isdisjoint(a.xref for a in second.annots()))
                child = next(a for a in first.annots() if a.irt_xref)
                child.set_info(content="変更")
                child.update()
                with fitz.open(stream=out.tobytes(), filetype="pdf") as edited:
                    self.assertIn(("変更", "親"), threads(edited[0]))
                    self.assertIn(("返信", "親"), threads(edited[1]))

    def test_cropped_rotated_spread_and_unsplit_portrait(self):
        with fitz.open() as src:
            p = src.new_page(width=600, height=900)
            p.set_cropbox(fitz.Rect(50, 50, 550, 850))
            p.set_rotation(90)
            point = fitz.Point(610, 150) * p.derotation_matrix
            parent = p.add_text_annot(point, "回転")
            reply(p, parent, "回転へ", fitz.Point(80, 120) * p.derotation_matrix)
            portrait = src.new_page(width=400, height=600)
            reply(portrait, portrait.add_text_annot((100, 150), "縦"), "縦へ")
            with split(src) as out:
                self.assertEqual(len(out), 3)
                self.assertEqual(threads(out[0]), [])
                self.assertIn(("回転へ", "回転"), threads(out[1]))
                self.assertIn(("縦へ", "縦"), threads(out[2]))

    def test_file_round_trip_keeps_image_sharing_and_source_bytes(self):
        with TemporaryDirectory() as folder, fitz.open() as src:
            path = Path(folder) / "見開き.pdf"
            image = 0
            for i in range(3):
                p = src.new_page(width=800, height=500)
                image = p.insert_image(p.rect, xref=image, pixmap=fitz.Pixmap(fitz.csRGB, 2, 2, bytes(12), False))
                reply(p, p.add_text_annot((390, 100), f"親{i}"), f"返信{i}")
            src.save(path)
            original = path.read_bytes()
            req = engine.validate(dict(operation="split", inputs=[str(path)], pages="1,3"))
            with patch.object(engine, "emit"):
                engine.run(req)
            self.assertEqual(path.read_bytes(), original)
            with fitz.open(path.with_name("見開き_単頁.pdf")) as out:
                self.assertEqual(len(out), 4)
                self.assertEqual(len({p.get_images()[0][0] for p in out}), 1)
                for page, i in zip(out, [0, 0, 2, 2]):
                    self.assertIn((f"返信{i}", f"親{i}"), threads(page))

    def test_copy_failure_restores_input_and_cycles_do_not_hang(self):
        with fitz.open() as src:
            p = src.new_page(width=800, height=500)
            parent = p.add_text_annot((620, 300), "親")
            child = reply(p, parent, "子")
            with patch.object(fitz.Document, "insert_pdf", side_effect=engine.Cancelled):
                with self.assertRaises(engine.Cancelled):
                    engine.split_document(src, {}, [0])
            self.assertIn(("子", "親"), threads(p))
            src.xref_set_key(parent.xref, "IRT", f"{child.xref} 0 R")
            with self.assertRaisesRegex(ValueError, "コメントと返信"):
                engine.split_document(src, {}, [0])
