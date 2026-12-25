import unittest

from equivalence.sql import analyze, ordered_predicates


def statement(sql, *args):
    return {"sql": sql, "args": list(args)}


def query(sql, *args):
    return analyze([statement(sql, *args)])["statements"][0]


class MySQL(unittest.TestCase):
    def test_filters_in_joins_groups_and_reads(self):
        raw = """
            SELECT a.id, COUNT(b.id) AS total FROM authors a
            INNER JOIN books b ON b.region=a.region AND b.author_id=a.id
            WHERE (a.age BETWEEN ? AND ? AND b.removed IS NULL) AND a.region=?
            GROUP BY a.id HAVING MIN(b.year)>? AND COUNT(b.id)>=?
            ORDER BY a.id ASC LIMIT ?
        """
        other = """
            SELECT x.id, COUNT(y.id) AS total FROM `authors` AS x
            JOIN books y ON y.author_id=x.id AND y.region=x.region
            WHERE x.region='North' AND y.removed IS NULL AND x.age BETWEEN 30 AND 50
            GROUP BY x.id HAVING COUNT(y.id)>=2 AND MIN(y.year)>2000
            ORDER BY x.id LIMIT 10
        """
        result = query(raw, 30, 50, "North", 2000, 2, 10)
        self.assertEqual(result, query(other))
        for before, after in (
            ("y.author_id=x.id", "y.author_id=y.id"),
            ("JOIN", "LEFT JOIN"),
            ("North", "north"),
            (">=2", ">2"),
            ("AS total", "AS n"),
            ("ORDER BY x.id", "ORDER BY x.id DESC"),
            ("LIMIT 10", "LIMIT 20"),
        ):
            with self.subTest(after=after):
                self.assertNotEqual(result, query(other.replace(before, after)))

    def test_bind_order_in_nested_queries_comments_and_limits(self):
        raw = """
            SELECT '?', (SELECT ? FROM readings r WHERE r.id = ?) AS reading
            FROM stations /* ? */ WHERE name = ? LIMIT ?, ?
        """
        self.assertEqual(
            query(raw, 4.5, 7, "Who's there?", 20, 5),
            query(
                "SELECT '?', (SELECT 4.5 FROM readings WHERE readings.id = 7) AS reading "
                "FROM stations WHERE name = 'Who''s there?' LIMIT 5 OFFSET 20"
            ),
        )
        values = [1, "1", 1.0, True, None, "NULL"]
        self.assertEqual(len({query("SELECT ?", x) for x in values}), len(values))

    def test_order_and_group_bind_is_a_value_not_a_column_position(self):
        for tail in (
            "ORDER BY ? DESC, id LIMIT 1",
            "ORDER BY id, ((?))",
            "GROUP BY ?",
            "GROUP BY id, (?)",
        ):
            sql = "SELECT rank_no, id FROM entries " + tail
            with self.subTest(sql=sql):
                self.assertNotEqual(query(sql, 1), query(sql.replace("?", "1")))
                self.assertNotEqual(query(sql, 1), query(sql, 2))
        nested = "SELECT id FROM (SELECT id FROM t ORDER BY ? LIMIT 1) a"
        self.assertNotEqual(query(nested, 1), query(nested.replace("?", "1")))
        limit = "SELECT id FROM entries ORDER BY id LIMIT ?"
        self.assertEqual(query(limit, 1), query(limit.replace("?", "1")))

    def test_update_modifiers_keep_the_write_target_and_conflict_policy(self):
        for modifier in ("LOW_PRIORITY", "IGNORE", "LOW_PRIORITY IGNORE"):
            sql = f"UPDATE {modifier} pending p SET p.active=? WHERE p.id=?"
            with self.subTest(modifier=modifier):
                result = analyze([statement(sql, 0, 42)])
                self.assertEqual(result["effects"][0]["tables"], ["pending"])
                canonical = result["statements"][0]
                self.assertNotEqual(
                    canonical, query(sql.replace("pending", "archived"), 0, 42)
                )
                self.assertNotEqual(canonical, query(sql.replace(modifier, ""), 0, 42))
                self.assertEqual(
                    canonical, query(sql.replace(modifier, modifier.lower()), 0, 42)
                )
        self.assertEqual(
            analyze([statement("UPDATE `LOW_PRIORITY` SET id=1")])["effects"][0][
                "tables"
            ],
            ["LOW_PRIORITY"],
        )

    def test_aliases_preserve_correlations_and_output_labels(self):
        raw = (
            "SELECT p.id FROM nodes p WHERE EXISTS "
            "(SELECT 1 FROM nodes c WHERE c.parent_id=p.id)"
        )
        renamed = raw.replace("p.", "root.").replace("nodes p", "nodes root")
        self.assertEqual(query(raw), query(renamed))
        self.assertNotEqual(query(raw), query(raw.replace("=p.id", "=c.id")))
        select = "SELECT n.weight AS rank_no FROM nodes n ORDER BY "
        self.assertNotEqual(query(select + "rank_no"), query(select + "n.rank_no"))
        self.assertEqual(
            query("SELECT COUNT(*) AS n FROM nodes x WHERE x.id=?", 7),
            query("SELECT COUNT(*) AS n FROM nodes WHERE id=7"),
        )

    def test_upserts_keep_new_and_existing_rows_distinct(self):
        raw = (
            "INSERT INTO counters (id, n) VALUES (1, 2) AS fresh "
            "ON DUPLICATE KEY UPDATE n=fresh.n"
        )
        self.assertEqual(query(raw), query(raw.replace("fresh", "incoming")))
        self.assertNotEqual(query(raw), query(raw.replace("fresh.n", "counters.n")))

    def test_only_safe_conjunctions_are_reordered(self):
        base = "SELECT * FROM readings WHERE "
        self.assertEqual(
            query(base + "z=4 AND (a=1 OR b=2)"),
            query(base + "(a=1 OR b=2) AND z=4"),
        )
        self.assertNotEqual(
            query(base + "z=4 AND (a=1 OR b=2)"),
            query(base + "z=4 AND a=1 OR b=2"),
        )
        for term in ("RAND()>0.5", "ok(a)", "1/z>1", "a IN (SELECT b FROM thresholds)"):
            with self.subTest(term=term):
                self.assertNotEqual(
                    query(base + f"z<>0 AND {term}"), query(base + f"{term} AND z<>0")
                )

    def test_adapter_receives_correctly_bound_reordered_filter(self):
        item = statement(
            "SELECT id FROM bins WHERE zone=? AND floor=? LIMIT ?", "E", 2, 5
        )
        self.assertEqual(
            ordered_predicates(item),
            statement("SELECT id FROM bins WHERE floor = 2 AND zone = 'E' LIMIT 5"),
        )

    def test_transaction_reads_keep_multiplicity_scope_and_order(self):
        begin, end = statement("BEGIN"), statement("COMMIT")
        lock = statement("SELECT id FROM queues WHERE id = 7 FOR UPDATE")
        read = statement("SELECT remaining FROM slots WHERE id = ?", 3)
        save = statement("UPDATE slots SET remaining=4 WHERE id=3")

        def events(*statements):
            return analyze(list(statements))["effects"]

        checked = events(read, begin, lock, read, save, end)
        self.assertEqual(
            [event["kind"] for event in checked],
            ["begin", "lock", "read", "update", "commit"],
        )
        self.assertEqual(checked[2]["tables"], ["slots"])
        self.assertNotEqual(checked, events(read, begin, lock, save, end))
        self.assertNotEqual(checked, events(read, begin, lock, save, read, end))
        self.assertNotEqual(checked, events(read, begin, lock, save, end, read))
        other = statement("SELECT remaining FROM slots WHERE id=5")
        self.assertNotEqual(checked, events(read, begin, lock, other, save, end))
        self.assertNotEqual(events(read, lock, read), events(read, lock))
        self.assertEqual(events(read, read), [])
        batch = statement("SELECT remaining FROM slots WHERE id IN (?)", 3)
        self.assertEqual(
            events(begin, lock, batch, end), events(begin, lock, read, end)
        )
        self.assertNotEqual(
            query("SELECT id IN (1) FROM slots"), query("SELECT id = 1 FROM slots")
        )

    def test_effects_preserve_order_modes_targets_and_rollback(self):
        begin = statement("START TRANSACTION")
        lock = statement(
            "SELECT j.* FROM jobs j WHERE j.id=? FOR UPDATE SKIP LOCKED", 6
        )
        edit = statement("UPDATE jobs SET state=? WHERE id=?", "assigned", 6)
        audit = statement(
            "INSERT INTO history.jobs (id,state) VALUES (?,?) AS incoming "
            "ON DUPLICATE KEY UPDATE state=incoming.state",
            6,
            "assigned",
        )
        close = statement("ROLLBACK")
        read = statement("SELECT id FROM jobs WHERE id=6")
        self.assertNotEqual(
            analyze([begin, read, lock, close])["effects"],
            analyze([begin, lock, read, close])["effects"],
        )
        events = analyze([begin, lock, edit, audit, close])["effects"]
        self.assertEqual(
            events,
            [
                {"kind": "begin"},
                {
                    "kind": "lock",
                    "position": 2,
                    "mode": "update",
                    "tables": ["jobs"],
                    "where": "`id` = 6",
                    "wait": "skip_locked",
                },
                {"kind": "update", "tables": ["jobs"]},
                {"kind": "insert", "tables": ["history.jobs"]},
                {"kind": "rollback"},
            ],
        )
        self.assertNotEqual(
            events, analyze([begin, edit, lock, audit, close])["effects"]
        )
        self.assertNotEqual(
            events, analyze([begin, lock, edit, audit, statement("COMMIT")])["effects"]
        )
        self.assertEqual(
            analyze([statement("SELECT * FROM jobs LOCK IN SHARE MODE")]),
            analyze([statement("SELECT * FROM jobs FOR SHARE")]),
        )
        self.assertEqual(
            analyze([statement("DELETE FROM jobs WHERE id=?", 6)])["effects"],
            [{"kind": "delete", "tables": ["jobs"]}],
        )

    def test_incomplete_or_unsupported_evidence_is_not_a_match(self):
        for trace in (
            None,
            [None],
            [{}],
            [{**statement("SELECT 1"), "error": True}],
            [statement("SELECT ?")],
            [statement("SELECT :id")],
            [statement("SELECT ?", 1, 2)],
            [statement("SELECT ?", b"bin")],
            [statement("SELECT ?", float("nan"))],
            [statement("SELECT 1; SELECT 2")],
            [statement("DROP TABLE jobs")],
            [statement("SELECT FROM jobs")],
            [statement("SELECT 'unterminated")],
            [statement("SELECT other.id FROM jobs")],
            [statement("UPDATE jobs")],
            [statement("WITH q AS (SELECT 1) UPDATE LOW_PRIORITY jobs SET value=1")],
            [statement("UPDATE IGNORE LOW_PRIORITY jobs SET value=1")],
            [statement("DELETE LOW_PRIORITY FROM jobs")],
            [statement("INSERT INTO jobs")],
            [statement("SELECT * FROM jobs /*!80000 FOR UPDATE */")],
            [statement("SELECT * FROM jobs FOR UPDATE OF jobs")],
            [statement("SELECT * FROM jobs FOR UPDATE WAIT 10")],
            [statement("UPDATE a JOIN b ON a.id=b.id SET b.done=TRUE")],
            [statement("BEGIN")],
            [statement("COMMIT")],
            [statement("ROLLBACK")],
            [statement("BEGIN"), statement("BEGIN"), statement("COMMIT")],
            [statement("BEGIN"), statement("ROLLBACK TO SAVEPOINT x")],
        ):
            with self.subTest(trace=trace), self.assertRaises(ValueError):
                analyze(trace)
