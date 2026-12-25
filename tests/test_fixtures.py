"""Exercise guarded fixture edits using the snapshot reader's query contract."""

import unittest
from unittest.mock import Mock

from equivalence.fixtures import explore
from equivalence.model import Unsupported
from equivalence.recording import Sample


def snapshot(n=0, title="sample"):
    return {"lots": {"[1]": {"id": 1, "n": n, "title": title}}}


BASE = snapshot()
EDITED = snapshot(1)
ACK = [["1"]]


def reader(schema, states=(), replies=()):
    db = Mock(side_effect=states)
    db.metadata = [[schema]]
    db.tables = [("lots", {"id": "int", "n": "int", "title": "text"}, ["id"])]
    db.query.side_effect = replies
    return db


def measure(clone, sample, columns=("lots.n",), limit=1, initial=BASE):
    return explore(initial, clone, columns, limit, sample, baseline_reader=reader("41"))


class FixtureTests(unittest.TestCase):
    def test_scope_and_initial_data_checked_before_edit(self):
        for db, columns, limit in (
            (reader("41"), ["lots.n"], 1),
            (reader("42", [EDITED]), ["lots.n"], 1),
            (reader("42", [BASE]), ["lots.id"], 1),
            (reader("42", [BASE]), ["lots.n;"], 1),
            (reader("42", [BASE]), ["lots.*"], 1),
            (reader("42"), ["lots.n", "lots.title"], 1),
            (reader("42"), ["lots.n"], 129),
        ):
            with (
                self.subTest(columns=columns, limit=limit),
                self.assertRaises(Unsupported),
            ):
                measure(db, Mock(), columns, limit)
            db.query.assert_not_called()
        restricted = reader("42", [BASE], [[]])
        with self.assertRaises(Unsupported):
            measure(restricted, Mock())
        self.assertEqual(restricted.query.call_count, 1)

    def test_two_observations_then_restore_per_field(self):
        text = snapshot(title="x")
        clone = reader(
            "42",
            [BASE, EDITED, BASE, text, BASE],
            [[["n"]], [["title"]], ACK, ACK, ACK, ACK],
        )
        sample = Mock(
            side_effect=[
                Sample({}, {}, state, state) for state in (EDITED, EDITED, text, text)
            ]
        )
        trials = measure(clone, sample, ["lots.title", "lots.n"], 2)
        self.assertEqual([a.before for a, _ in trials], [EDITED, text])
        self.assertEqual(sample.call_count, 4)
        change, restore = [c.args[0] for c in clone.query.call_args_list[2:4]]
        for sql in (change, restore):
            self.assertIn("HEX(DATABASE()) = '42'", sql)
            self.assertIn("`id` <=> 1", sql)
        self.assertIn("SET `n` = 1", change)
        self.assertIn("`n` <=> 0", change)
        self.assertIn("SET `n` = 0", restore)
        self.assertIn("`n` <=> 1", restore)

    def test_cleanup_on_failed_measurement_and_lost_acknowledgement(self):
        for result in (ACK, TimeoutError()):
            with self.subTest(result=result):
                clone = reader("42", [BASE, EDITED, BASE], [[["n"]], result, ACK])
                with self.assertRaises(TimeoutError):
                    measure(clone, Mock(side_effect=TimeoutError()))
                self.assertEqual(clone.query.call_count, 3)

    def test_unexpected_changes_cannot_become_source_evidence(self):
        sample = Mock(return_value=Sample({}, {}, EDITED, BASE))
        for reply, observed in (
            (ACK, EDITED),
            (ACK, snapshot(1, "new")),
            ([["0"]], EDITED),
        ):
            with self.subTest(reply=reply):
                clone = reader("42", [BASE, observed, BASE], [[["n"]], reply, ACK])
                with self.assertRaises(Unsupported):
                    measure(clone, sample)
                if reply != ACK:
                    self.assertEqual(clone.query.call_count, 2)

    def test_text_uses_hex_literals_in_both_directions(self):
        title = "O'Brien\n東京"
        initial, edited = snapshot(title=title), snapshot(title="x")
        clone = reader("42", [initial, edited, initial], [[["title"]], ACK, ACK])
        sample = Mock(return_value=Sample({}, {}, edited, edited))
        measure(clone, sample, ["lots.title"], initial=initial)
        for call in clone.query.call_args_list[1:]:
            self.assertNotIn(title, call.args[0])
            self.assertIn(title.encode().hex(), call.args[0])
