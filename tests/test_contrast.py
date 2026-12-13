"""Text colours stay readable on every background they can sit on, in both themes."""
import unittest

from taset_neo.desktop import DARK, LIGHT

TEXT = ("ink", "ink_soft", "muted", "accent", "warn", "danger")
BACKGROUNDS = ("canvas", "surface", "sidebar", "field", "hover", "selected", "chip", "accent_soft", "warn_soft",
               "danger_soft")
FILLS = (("on_accent", "accent"), ("on_accent", "accent_hover"), ("on_ink", "ink_button"), ("on_ink", "ink_button_hover"))
MINIMUM = 4.5  # WCAG AA for normal-size text


def luminance(colour):
    parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    parts = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in parts]
    return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]


def contrast(first, second):
    high, low = sorted((luminance(first), luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


class Contrast(unittest.TestCase):
    def test_text_on_every_background(self):
        for name, theme in (("light", LIGHT), ("dark", DARK)):
            for text in TEXT:
                for background in BACKGROUNDS:
                    with self.subTest(theme=name, text=text, background=background):
                        self.assertGreaterEqual(contrast(theme[text], theme[background]), MINIMUM)

    def test_text_on_filled_buttons(self):
        for name, theme in (("light", LIGHT), ("dark", DARK)):
            for text, fill in FILLS:
                with self.subTest(theme=name, text=text, fill=fill):
                    self.assertGreaterEqual(contrast(theme[text], theme[fill]), MINIMUM)
