import unittest

from .channel import parse_channel


class ChannelSequenceTests(unittest.TestCase):
    def test_compact_sequence_matches_named_fields_for_both_sides(self):
        named = {"text": "1H | 准备: ×★↓ | 引导: ×★↓\n4H | 准备: ✓★6↓ | 引导: 6\n"
                         "1W | 准备: ↑ | 引导: 2\n1M | 准备: - | 引导: -"}
        compact = {"text": [
            {"text": "1H | ▼: ×★↓ | ▼: ×★↓\n4h ｜ ▲：✓★6↓ ｜ ▼：6\n"},
            "1W | ▲: ↑ | ▲: 2\n1M | •: - | •: -",
        ]}
        for side in (1, -1):
            with self.subTest(side=side):
                parsed = parse_channel(compact, side, 0, 0, 3)
                self.assertEqual(parsed, parse_channel(named, side, 0, 0, 3, include_compact=False))
                vector = parsed["features"]
                self.assertEqual(vector["arrow_total"], -2 * side)
                self.assertEqual(vector["arrow_large"], side)
                self.assertEqual(vector["arrow_4h"], -side)
                self.assertEqual(vector["arrow_1w"], side)

    def test_zero_arrows_are_distinct_from_missing_or_legacy_inputs(self):
        message = {"text": "4H | ▲: 8 | ▲: 8\n1W | •: - | •: -"}
        current = parse_channel(message, 1, 0, 0, 2)["features"]
        legacy = parse_channel(message, 1, 0, 0, 2, include_compact=False)["features"]
        for key in ("arrow_total", "arrow_large", "arrow_4h", "arrow_1w"):
            self.assertEqual(current[key], 0)
            self.assertIsNone(legacy[key])

    def test_unrelated_and_incomplete_lines_do_not_supply_arrows(self):
        message = {"text": "2H | ▲: ↑ | ▼: ↓\n4H | ▲: ↑ | 评论: ↓\n"
                           "1W | ▼: | ▲: 7\n1D | ▲: 2 | ▼: 3 | 评论↑"}
        vector = parse_channel(message, 1, 0, 0, 2)["features"]
        self.assertIsNone(vector["arrow_total"])
