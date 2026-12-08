import unittest

from raccoon.canvas import Canvas, Encoder, to256
from raccoon.fmt import clean, fit_path, human
from raccoon.term import parse_keys


class CanvasTest(unittest.TestCase):
    def test_pixels_compose_into_half_blocks(self):
        c = Canvas(4, 1)
        c.px(0, 0, (255, 0, 0))
        c.px(1, 1, (0, 255, 0))
        c.px(2, 0, (1, 1, 1))
        c.px(2, 1, (2, 2, 2))
        c.px(3, 0, (9, 9, 9))
        c.px(3, 1, (9, 9, 9))
        chars = [cell[0] for cell in c.cells()]
        self.assertEqual(chars, ["▀", "▄", "▀", "█"])
        self.assertIsNone(c.cells()[0][2], "transparent halves keep the terminal background")
        self.assertEqual(c.cells()[2][2], (2, 2, 2))

    def test_text_replaces_pixels_and_clips(self):
        c = Canvas(5, 2)
        c.px(1, 0, (1, 2, 3))
        c.text(-2, 0, "abcdefg")
        c.text(0, 5, "offscreen")
        self.assertEqual(c.plain(), ["cdefg", "     "])

    def test_encoder_only_redraws_what_changed(self):
        enc = Encoder()
        c = Canvas(40, 10)
        c.text(0, 0, "hello", (200, 200, 200))
        first = enc.frame(c)
        self.assertIn("\033[2J", first)
        same = enc.frame(c)
        self.assertNotIn("hello", same)
        c2 = Canvas(40, 10)
        c2.text(0, 0, "hello", (200, 200, 200))
        c2.text(10, 5, "x", (1, 2, 3))
        delta = enc.frame(c2)
        self.assertIn("\033[6;11H", delta)
        self.assertNotIn("hello", delta)
        self.assertLess(len(delta), 60)

    def test_256_colour_fallback(self):
        self.assertEqual(to256((0, 0, 0)), 16)
        self.assertEqual(to256((255, 255, 255)), 231)
        self.assertIn(to256((128, 128, 128)), range(232, 256))
        enc = Encoder(truecolor=False)
        c = Canvas(2, 1)
        c.text(0, 0, "a", (255, 0, 0))
        self.assertIn("38;5;196", enc.frame(c))


class TextTest(unittest.TestCase):
    def test_filenames_cannot_inject_escape_sequences(self):
        self.assertEqual(clean("evil\x1b[2Jname\n"), "evil?[2Jname?")

    def test_decomposed_accents_are_one_cell(self):
        self.assertEqual(clean("Résumé"), "Résumé")

    def test_wide_glyphs_are_replaced(self):
        self.assertEqual(len(clean("写真.jpg")), len("写真.jpg"))

    def test_sizes(self):
        self.assertEqual(human(0), "0 bytes")
        self.assertEqual(human(72e6), "72 MB")
        self.assertEqual(human(1.6e6), "1.6 MB")
        self.assertEqual(human(18.4e9), "18.4 GB")
        self.assertEqual(human(211e9), "211 GB")

    def test_paths_keep_their_ends(self):
        p = fit_path("~/projects/some/very/long/path/to/node_modules", 24)
        self.assertEqual(len(p), 24)
        self.assertTrue(p.startswith("~/proj"))
        self.assertTrue(p.endswith("node_modules"))


class KeysTest(unittest.TestCase):
    def test_arrows_and_plain_keys(self):
        self.assertEqual(parse_keys("\x1b[A\x1b[Bj\r ")[0], ["up", "down", "j", "enter", "space"])
        self.assertEqual(parse_keys("\x1bOA")[0], ["up"])

    def test_split_sequences_wait_for_the_rest(self):
        keys, rest = parse_keys("\x1b[")
        self.assertEqual((keys, rest), ([], "\x1b["))
        keys, rest = parse_keys(rest + "B")
        self.assertEqual((keys, rest), (["down"], ""))

    def test_terminal_replies_are_not_keys(self):
        keys, _ = parse_keys("\x1b]11;rgb:0000/0000/0000\x1b\\\x1b[?62;22cq")
        self.assertEqual(keys, ["q"])

    def test_lone_escape_waits(self):
        self.assertEqual(parse_keys("\x1b"), ([], "\x1b"))
        self.assertEqual(parse_keys("\x1bx")[0], ["esc", "x"])


if __name__ == "__main__":
    unittest.main()
