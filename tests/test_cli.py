from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.oxml.ns import qn


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class ExistingPptxCliTests(unittest.TestCase):
    def test_svg_uses_reference_theme_as_editable_static_shapes(self):
        with tempfile.TemporaryDirectory(prefix="md2ppt-svg-") as directory:
            work = Path(directory)
            section = work / "section"
            section.mkdir()
            source = work / "deck.md"
            source.write_text("# 팔레트\n\n![](section/page.md)\n", encoding="utf-8")
            (section / "page.md").write_text("![견본](<테마 견본.SVG>)\n", encoding="utf-8")
            svg = section / "테마 견본.SVG"
            original = b'''<svg xmlns="http://www.w3.org/2000/svg" width="200" height="100" viewBox="0 0 100 100">
              <style>
                svg { --svg4ppt-fallback-accent-1: #123456;
                      --svg4ppt-fallback-font-body: "Segoe UI", sans-serif;
                      --swatch: var(--accent-1, var(--svg4ppt-fallback-accent-1));
                      font-family: var(--font-body, var(--svg4ppt-fallback-font-body)); }
                .swatch { fill: var(--swatch); stroke: var(--dark-1); stroke-opacity: 16%; rx: 3px;
                          animation: move 1s infinite; }
                @keyframes move { from { transform: translateY(50px); } }
              </style>
              <rect class="swatch" width="20" height="20">
                <animate attributeName="y" from="50" to="80" dur="1s" />
              </rect>
              <rect x="20" width="20" height="20" rx="6" ry="2"
                    style="fill: var(--light-1); stroke: red; stroke-opacity: 0" />
              <rect x="40" width="20" height="20" fill="var(--missing, var(--absent, #AB12AB))" />
              <line x2="30" y2="10" />
              <text x="5" y="35" font-family="CSS Font" font-size="16px">SVG &#54620;&#44544;</text>
              <text x="5" y="50" font-size="9pt">Points</text>
            </svg>'''
            svg.write_bytes(original)
            output = work / "deck.pptx"
            completed = subprocess.run(
                [
                    sys.executable, str(PROJECT_ROOT / "main.py"), "-i", str(source),
                    "-o", str(output), "--no-toc", "--template", "default", "--ref",
                    str(PROJECT_ROOT / "md2ppt" / "refs" / "hanaro.pptx"),
                ],
                cwd=work,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr + completed.stdout)
            group = Presentation(output).slides[1].shapes[-1]
            self.assertEqual(group.shape_type, MSO_SHAPE_TYPE.GROUP)
            self.assertEqual(group.name, svg.name)
            tinted, transparent, unoutlined, line, text_box, points_box = group.shapes
            self.assertEqual(
                [str(shape.fill.fore_color.rgb) for shape in (tinted, transparent, unoutlined)],
                ["009591", "FFFFFF", "AB12AB"],
            )
            outline = tinted._element.spPr.find(f"{qn('a:ln')}/{qn('a:solidFill')}/{qn('a:srgbClr')}")
            self.assertEqual(outline.get("val"), "1C1C1C")
            self.assertEqual(outline.find(qn("a:alpha")).get("val"), "16000")
            for shape in (transparent, unoutlined, line):
                self.assertIsNotNone(shape._element.spPr.find(f"{qn('a:ln')}/{qn('a:noFill')}"))
            self.assertAlmostEqual(tinted.adjustments[0], 3 / 20)
            path = transparent._element.spPr.find(f"{qn('a:custGeom')}/{qn('a:pathLst')}/{qn('a:path')}")
            arcs = path.findall(qn("a:arcTo"))
            self.assertEqual(len(arcs), 4)
            for arc in arcs:
                self.assertAlmostEqual(int(arc.get("wR")) / int(path.get("w")), 6 / 20, places=5)
                self.assertAlmostEqual(int(arc.get("hR")) / int(path.get("h")), 2 / 20, places=5)
            run = text_box.text_frame.paragraphs[0].runs[0]
            self.assertEqual(run.text, "SVG 한글")
            scale = group._element.chExt.cx / (200 * 9525)
            self.assertAlmostEqual(run.font.size.pt, 12 * scale, delta=0.02)
            points_run = points_box.text_frame.paragraphs[0].runs[0]
            self.assertAlmostEqual(points_run.font.size.pt, 9 * scale, delta=0.02)
            properties = run._r.get_or_add_rPr()
            for slot in ("latin", "ea"):
                self.assertEqual(properties.find(qn(f"a:{slot}")).get("typeface"), "에스코어 드림 4 Regular")
            self.assertAlmostEqual(group.shapes[0].left / group.width, 0.25, places=5)
            self.assertEqual(group.shapes[0].top, 0)
            with zipfile.ZipFile(output) as package:
                self.assertNotIn(b"<p:timing", package.read("ppt/slides/slide2.xml"))
            self.assertEqual(svg.read_bytes(), original)

    def test_serve_help_exposes_theme_option(self):
        completed = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "main.py"), "serve", "--help"],
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("--theme", completed.stdout)

    def test_template_ref_no_toc_and_debug_options_still_work(self):
        with tempfile.TemporaryDirectory(prefix="md2ppt-cli-") as directory:
            work = Path(directory)
            source = work / "간단한 발표.md"
            source.write_text(
                "---\ntitle: 회귀 확인\nauthor: 테스트\n---\n# 첫 장\n본문입니다.\n",
                encoding="utf-8",
            )
            debug_dir = work / "debug"
            commands = [
                [
                    sys.executable, str(PROJECT_ROOT / "main.py"), "-i", str(source),
                    "-o", str(work / "default.pptx"), "--no-toc", "--debug",
                    "--debug-dir", str(debug_dir),
                ],
                [
                    sys.executable, str(PROJECT_ROOT / "main.py"), "-i", str(source),
                    "-o", str(work / "named-template.pptx"), "--template", "hanaro",
                ],
                [
                    sys.executable, str(PROJECT_ROOT / "main.py"), "-i", str(source),
                    "-o", str(work / "reference.pptx"), "--ref",
                    str(PROJECT_ROOT / "md2ppt" / "refs" / "default.pptx"),
                ],
            ]
            for command in commands:
                completed = subprocess.run(
                    command,
                    cwd=PROJECT_ROOT,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                )
                self.assertEqual(
                    completed.returncode,
                    0,
                    (completed.stderr or "") + (completed.stdout or ""),
                )

            for output in ("default.pptx", "named-template.pptx", "reference.pptx"):
                output_path = work / output
                self.assertTrue(output_path.is_file())
                with zipfile.ZipFile(output_path) as package:
                    self.assertIn("ppt/presentation.xml", package.namelist())
            self.assertEqual(len(Presentation(work / "default.pptx").slides), 2)
            self.assertEqual(len(Presentation(work / "named-template.pptx").slides), 3)
            self.assertEqual(len(Presentation(work / "reference.pptx").slides), 3)
            for debug_file in (
                "0_flattened.md",
                "1_markdown_to_json.json",
                "2_json_to_slide.json",
            ):
                self.assertTrue((debug_dir / debug_file).is_file())
            self.assertEqual(
                (debug_dir / "0_flattened.md").read_text(encoding="utf-8"),
                source.read_text(encoding="utf-8").rstrip("\n"),
            )

            listed = subprocess.run(
                [sys.executable, str(PROJECT_ROOT / "main.py"), "--list-templates"],
                cwd=PROJECT_ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=10,
            )
            self.assertEqual(listed.returncode, 0, listed.stderr)
            self.assertIn("default", listed.stdout.splitlines())
            self.assertIn("hanaro", listed.stdout.splitlines())


if __name__ == "__main__":
    unittest.main()
