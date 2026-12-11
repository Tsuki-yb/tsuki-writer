import math
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QDoubleSpinBox, QListWidget, QPushButton, QToolButton,
)

from wordplotter.model import VectorShape
from wordplotter.vector_editor import VectorEditorDialog
from wordplotter.vectors import shape_paths


class VectorEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def editor(self, **kwargs):
        dialog = VectorEditorDialog(**kwargs)
        self.addCleanup(dialog.close)
        dialog.show()
        self.application.processEvents()
        return dialog

    def tool(self, dialog, name):
        QTest.mouseClick(dialog.findChild(QToolButton, f"VectorTool_{name}"), Qt.MouseButton.LeftButton)

    def button(self, dialog, name):
        return dialog.findChild(QPushButton, f"Vector{name}")

    def spin(self, dialog, name):
        return dialog.findChild(QDoubleSpinBox, f"Vector{name}")

    def at(self, dialog, x, y):
        return dialog.canvas._transform().map(QPointF(x, y)).toPoint()

    def drag(self, dialog, *points):
        canvas = dialog.canvas
        positions = [self.at(dialog, *point) for point in points]
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=positions[0])
        for position in positions[1:]:
            QTest.mouseMove(canvas, position)
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=positions[-1])

    def assert_bounded(self, shape):
        self.assertIsInstance(shape.strokes, tuple)
        for stroke in shape.strokes:
            self.assertIsInstance(stroke, tuple)
            for point in stroke:
                self.assertIsInstance(point, tuple)
                x, y = point
                self.assertTrue(math.isfinite(x) and math.isfinite(y))
                self.assertTrue(0 <= x <= shape.width_mm and 0 <= y <= shape.height_mm, point)

    def test_canvas_conversion_preserves_aspect_and_y_down(self):
        for width, height in ((96.0, 21.0), (21.0, 96.0)):
            with self.subTest(width=width, height=height):
                dialog = self.editor(width_mm=width, height_mm=height)
                frame, scale = dialog.canvas._view()
                self.assertAlmostEqual(frame.width() / frame.height(), width / height)
                self.assertAlmostEqual(frame.center().x(), dialog.canvas.width() / 2)
                self.assertAlmostEqual(frame.center().y(), dialog.canvas.height() / 2)
                position = QPointF(frame.left() + 2.5 * scale, frame.top() + 8.25 * scale)
                x, y = dialog.canvas._to_mm(position)
                self.assertAlmostEqual(x, 2.5)
                self.assertAlmostEqual(y, 8.25)
                dialog.close()

    def test_geometric_tools_and_freehand_export_as_one_block(self):
        dialog = self.editor()
        insert = self.button(dialog, "Insert")
        self.assertFalse(insert.isEnabled())
        dialog.accept()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected)
        dialog.findChild(QCheckBox, "VectorSnap").setChecked(True)
        cases = (
            ("line", ((13.2, 4.1), (2.3, 9.8))),
            ("rectangle", ((31, 18), (21, 8))),
            ("ellipse", ((39, 9), (51, 17))),
            ("triangle", ((43, 24), (55, 33))),
            ("freehand", ((6, 26), (8, 32), (12, 28), (17, 34))),
        )
        for tool, points in cases:
            self.tool(dialog, tool)
            self.drag(dialog, *points)

        shape = dialog.drawing()
        self.assert_bounded(shape)
        self.assertEqual((shape.width_mm, shape.height_mm), (70.0, 45.0))
        line, rectangle, ellipse, triangle, freehand = shape.strokes
        self.assertEqual(line, ((13, 4), (2, 10)))
        self.assertEqual(rectangle, ((21, 8), (31, 8), (31, 18), (21, 18), (21, 8)))
        self.assertEqual(ellipse, tuple((39 + x, 9 + y) for x, y in shape_paths("ellipse", 12, 8).strokes[0]))
        self.assertEqual(triangle, ((49, 24), (55, 33), (43, 33), (49, 24)))
        self.assertEqual(freehand, cases[-1][1])
        self.assertTrue(insert.isEnabled())
        QTest.mouseClick(insert, Qt.MouseButton.LeftButton)
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(dialog.drawing(), shape)

    def test_resizing_ellipse_preserves_geometric_path(self):
        dialog = self.editor()
        dialog.findChild(QCheckBox, "VectorSnap").setChecked(True)
        self.tool(dialog, "ellipse")
        self.drag(dialog, (10, 10), (30, 30))
        circle = dialog.drawing()
        self.spin(dialog, "SelectionWidth").setValue(30)
        self.spin(dialog, "SelectionHeight").setValue(10)
        ellipse, = dialog.drawing().strokes
        self.assertEqual(ellipse[0], ellipse[-1])
        for x, y in ellipse:
            self.assertAlmostEqual(((x - 25) / 15) ** 2 + ((y - 15) / 5) ** 2, 1)
        QTest.mouseClick(self.button(dialog, "Undo"), Qt.MouseButton.LeftButton)
        QTest.mouseClick(self.button(dialog, "Undo"), Qt.MouseButton.LeftButton)
        self.assertEqual(dialog.drawing(), circle)

    def test_select_move_delete_and_history_via_ui(self):
        initial = VectorShape(40, 25, (((4, 5), (12, 5)), ((22, 8), (27, 13))))
        dialog = self.editor(initial=initial)
        dialog.findChild(QCheckBox, "VectorSnap").setChecked(True)
        self.drag(dialog, (8, 5), (9, 6), (10, 7), (13, 9))
        moved = VectorShape(40, 25, (((9, 9), (17, 9)), initial.strokes[1]))
        self.assertEqual(dialog.drawing(), moved)
        QTest.keyClick(dialog.canvas, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(dialog.drawing(), initial)
        self.assertFalse(self.button(dialog, "Undo").isEnabled())
        QTest.mouseClick(self.button(dialog, "Redo"), Qt.MouseButton.LeftButton)
        self.assertEqual(dialog.drawing(), moved)

        QTest.mouseClick(dialog.canvas, Qt.MouseButton.LeftButton, pos=self.at(dialog, 25, 11))
        QTest.keyClick(dialog.canvas, Qt.Key.Key_Delete)
        self.assertEqual(dialog.drawing().strokes, moved.strokes[:1])
        QTest.mouseClick(self.button(dialog, "Undo"), Qt.MouseButton.LeftButton)
        self.assertEqual(dialog.drawing(), moved)
        objects = dialog.findChild(QListWidget, "VectorObjects")
        self.assertEqual(objects.currentRow(), 1)
        objects.setFocus()
        QTest.keyClick(objects, Qt.Key.Key_Delete)
        self.assertEqual(dialog.drawing().strokes, moved.strokes[:1])
        self.assertFalse(self.button(dialog, "Redo").isEnabled())
        QTest.mouseClick(self.button(dialog, "Delete"), Qt.MouseButton.LeftButton)
        self.assertFalse(self.button(dialog, "Insert").isEnabled())

    def test_imported_strokes_edit_independently_and_keep_exact_points(self):
        diagonal = ((1.23456, 2.34567), (12.45678, 10.11111))
        horizontal = ((7, 12), (16, 12))
        initial = VectorShape(25.12345, 18, (diagonal, horizontal, horizontal))
        dialog = self.editor(initial=initial, width_mm=70, height_mm=45)
        self.assertEqual(dialog.drawing(), initial)
        objects = dialog.findChild(QListWidget, "VectorObjects")
        self.assertEqual(objects.count(), 3)
        objects.setCurrentRow(1)
        self.assertFalse(self.spin(dialog, "SelectionHeight").isEnabled())
        self.spin(dialog, "SelectionY").setValue(14)
        self.spin(dialog, "SelectionWidth").setValue(12)
        self.assertEqual(dialog.drawing().strokes, (diagonal, ((7, 14), (19, 14)), horizontal))

        objects.setCurrentRow(0)
        field = self.spin(dialog, "SelectionX")
        field.setFocus()
        field.selectAll()
        QTest.keyClicks(field, "3.125")
        QTest.keyClick(field, Qt.Key.Key_Return)
        self.assertTrue(dialog.isVisible())
        self.assertEqual(dialog.drawing().strokes[0][0], (3.125, diagonal[0][1]))
        self.assertEqual(dialog.drawing().strokes[0][1][1], diagonal[1][1])
        self.assertEqual(dialog.drawing().width_mm, initial.width_mm)

    def test_bounds_reject_numeric_overflow_and_constrain_pointer(self):
        initial = VectorShape(40, 25, (((4, 5), (12, 5)),))
        dialog = self.editor(initial=initial)
        self.spin(dialog, "CanvasWidth").setValue(10)
        self.assertEqual(self.spin(dialog, "CanvasWidth").value(), 40)
        self.spin(dialog, "SelectionX").setValue(35)
        self.assertEqual(self.spin(dialog, "SelectionX").value(), 4)
        self.assertEqual(dialog.drawing(), initial)
        self.assertFalse(self.button(dialog, "Undo").isEnabled())
        self.spin(dialog, "CanvasWidth").setValue(32.5)
        self.assertEqual(dialog.drawing(), VectorShape(32.5, 25, initial.strokes))
        self.drag(dialog, (8, 5), (37, 0))
        self.assertEqual(tuple(x for x, _ in dialog.drawing().strokes[0]), (24.5, 32.5))
        self.tool(dialog, "line")
        canvas = dialog.canvas
        start = self.at(dialog, 20, 12)
        outside = QPoint(canvas.width() - 1, canvas.height() - 1)
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(canvas, outside)
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=outside)
        self.assertEqual(dialog.drawing().strokes[-1][-1], (32.5, 25))
        self.assert_bounded(dialog.drawing())

    def test_imports_zero_extent_and_rejects_invalid_geometry(self):
        line = shape_paths("line", 10, 0)
        dialog = self.editor(initial=line)
        self.assertEqual(dialog.drawing(), VectorShape(10, 0.001, line.strokes))
        wide = shape_paths("line", 2_000_000_000, 22)
        wide_dialog = self.editor(initial=wide)
        self.assertEqual(self.spin(wide_dialog, "CanvasWidth").value(), wide.width_mm)
        self.assertEqual(wide_dialog.drawing(), wide)
        for initial in (
            VectorShape(math.inf, 10, ()),
            VectorShape(40, 40, (((math.nan, 2), (2, 4)),)),
            VectorShape(40, 40, (((0, -1), (3, 4)),)),
            VectorShape(40, 40, (((0, 0), (41, 4)),)),
        ):
            with self.subTest(initial=initial), self.assertRaises(ValueError):
                VectorEditorDialog(initial=initial)
        for width in (0, -1, math.nan, math.inf, 2_000_000_001):
            with self.subTest(width=width), self.assertRaises(ValueError):
                VectorEditorDialog(width_mm=width)
