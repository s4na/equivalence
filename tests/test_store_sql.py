import unittest

from demo.store_sql import scopes


def statement(sql, *args):
    return {"sql": sql, "args": list(args)}


class StoreSQL(unittest.TestCase):
    def test_preloads_and_join_cover_the_same_rows(self):
        preloads = [
            statement("SELECT products.* FROM products WHERE products.id IN (5,2)"),
            statement("SELECT * FROM brands WHERE id=1"),
            statement(
                "SELECT * FROM variants WHERE product_id IN (2,5) ORDER BY id ASC"
            ),
            statement(
                "SELECT COUNT(*) AS count_all, product_id AS reviews_product_id "
                "FROM reviews WHERE product_id IN (2,5) GROUP BY product_id"
            ),
            statement(
                "SELECT product_id FROM favorites WHERE member_id=3 AND product_id IN (5,2)"
            ),
        ]
        join = """
            SELECT p.id,p.name,p.category,p.price,p.stock,f.product_id IS NOT NULL,
                   b.name,COALESCE(p.engraving,b.engraving),COALESCE(r.total,0),
                   v.size,v.ruling,v.stock,p.brand_id,p.engraving IS NULL
            FROM products p JOIN brands b ON b.id=p.brand_id
            JOIN variants v ON v.product_id=p.id
            LEFT JOIN favorites f ON f.product_id=p.id AND f.member_id=?
            LEFT JOIN (SELECT product_id,COUNT(*) AS total FROM reviews GROUP BY product_id) r
            ON r.product_id=p.id WHERE p.id IN (?,?) ORDER BY v.id
        """
        brands = {"2": 1, "5": 1}
        matched = scopes([statement(join, 3, 2, 5)], brands=brands)
        self.assertEqual(scopes(preloads), matched)
        self.assertNotEqual(scopes([statement(join, 4, 2, 5)], brands=brands), matched)
        with self.assertRaises(ValueError):
            scopes([statement(join, 3, 2, 5)])
        with self.assertRaises(ValueError):
            scopes(
                [statement(join.replace("b.id=p.brand_id", "b.id=p.id"), 3, 2, 5)],
                brands=brands,
            )

    def test_category_exclusion_and_limit(self):
        query = "SELECT id FROM products WHERE category=? AND id<>? ORDER BY id LIMIT ?"
        result = scopes([statement(query, "paper", 3, 2)])
        self.assertEqual(
            result, {"related": {"category": "paper", "exclude": 3, "limit": 2}}
        )
        self.assertNotEqual(result, scopes([statement(query, "paper", 3, 4)]))

    def test_upsert_checks_both_insert_and_duplicate_values(self):
        query = (
            "INSERT INTO cart_items (member_id,product_id,quantity) "
            "VALUES (?,?,?) ON DUPLICATE KEY UPDATE quantity=?"
        )
        self.assertEqual(
            scopes([statement(query, 3, 5, 2, 2)]),
            scopes(
                [
                    statement(
                        "INSERT INTO cart_items (product_id,quantity,member_id) "
                        "VALUES (5,2,3) AS values_alias ON DUPLICATE KEY UPDATE quantity=values_alias.quantity"
                    )
                ]
            ),
        )
        with self.assertRaises(ValueError):
            scopes([statement(query, 3, 5, 2, 1)])

    def test_lock_is_visible_even_without_an_edit(self):
        lock = statement("SELECT revision FROM catalog_state WHERE id=1 FOR UPDATE")
        edit = statement("UPDATE products SET price=? WHERE id=?", 950, 2)
        self.assertEqual(scopes([lock]), {"price_lock": [1]})
        self.assertNotEqual(scopes([lock, edit]), scopes([edit]))
        self.assertEqual(
            scopes([lock, edit])["writes"],
            [{"op": "update", "table": "products", "id": 2, "price": 950}],
        )

    def test_unsupported_or_incomplete_is_never_an_empty_scope(self):
        for item in (
            None,
            {},
            statement("SELECT * FROM members WHERE id=?"),
            statement("SELECT * FROM members WHERE id=?", True),
            statement("SELECT * FROM members WHERE id=3 OR id=4"),
            statement("SELECT * FROM variants WHERE product_id=1 ORDER BY id LIMIT 1"),
            statement("SELECT * FROM reviews WHERE product_id=1 ORDER BY id LIMIT 1"),
            statement("DELETE FROM favorites WHERE product_id=1"),
        ):
            with self.subTest(item=item), self.assertRaises(ValueError):
                scopes([item])
