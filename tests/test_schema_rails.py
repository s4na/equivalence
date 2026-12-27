"""Static Rails schema checks on independent synthetic declarations."""

import unittest

from equivalence.model import Unsupported
from equivalence.schema_rails import read_schema


def schema(body):
    return f"ActiveRecord::Schema[8.0].define do\n{body}\nend"


class SchemaRailsTests(unittest.TestCase):
    def test_order_types_nullability_and_quoted_defaults(self):
        shape = read_schema("""
            # A generated dump can include comments and grouped version digits.
            ActiveRecord::Schema[8.2].define(version: 2031_12_01_121314) do
              create_table "stamps", force: :cascade, id: :bigint do |row|
                row.string "title", limit: 70, default: "O'Brien", null: false
                row.boolean :used, default: false
                row.integer :count, limit: 1, default: -128
                row.float :weight, default: 0.5
                row.json :settings, default: nil
                row.binary :image
                row.datetime :printed, precision: nil
                row.timestamps precision: 0
              end
            end
        """)
        self.assertEqual(
            shape.tables["stamps"],
            [
                ("id", "INTEGER", True, None, True),
                ("title", "VARCHAR(70)", True, "'O''Brien'", False),
                ("used", "BOOLEAN", False, "FALSE", False),
                ("count", "INTEGER(1)", False, "-128", False),
                ("weight", "FLOAT", False, "0.5", False),
                ("settings", "JSON", False, "NULL", False),
                ("image", "BLOB", False, None, False),
                ("printed", "DATETIME", False, None, False),
                ("created_at", "DATETIME(0)", True, None, False),
                ("updated_at", "DATETIME(0)", True, None, False),
            ],
        )

    def test_foreign_keys_and_indexes_include_options_and_implicit_names(self):
        shape = read_schema(
            schema("""
            create_table :stamps, id: false do |t|
              t.references :album, null: false, foreign_key: true
              t.belongs_to :copy, index: { name: :by_copy, unique: true }
              t.datetime :checked
              t.index ["checked", "album_id"], name: "check_order"
            end
            create_table :albums do |t|
            end
            add_index :stamps, [:album_id, :copy_id], unique: true
            add_foreign_key :stamps, :stamps_backup, column: :copy_id, primary_key: :id,
                            name: :copy_key, on_delete: :nullify, on_update: :restrict
            create_table :stamps_backup do |t|
            end
        """)
        )
        self.assertEqual(
            shape.tables["stamps"],
            [
                ("album_id", "INTEGER", True, None, False),
                ("copy_id", "INTEGER", False, None, False),
                ("checked", "DATETIME(6)", False, None, False),
            ],
        )
        self.assertEqual(
            shape.keys,
            {
                ("stamps", "fk_rails_91160b562a"): ("album_id", "albums", "", ""),
                ("stamps", "copy_key"): (
                    "copy_id",
                    "stamps_backup",
                    "SET NULL",
                    "RESTRICT",
                ),
            },
        )
        self.assertEqual(
            shape.indexes,
            {
                "by_copy": ("stamps", ("copy_id",), True),
                "index_stamps_on_album_id": ("stamps", ("album_id",), False),
                "index_stamps_on_album_id_and_copy_id": (
                    "stamps",
                    ("album_id", "copy_id"),
                    True,
                ),
                "check_order": ("stamps", ("checked", "album_id"), False),
            },
        )

    def test_virtual_tables_preserve_order_and_tokenizer(self):
        shape = read_schema(
            schema("""
            create_virtual_table "entries", "fts5", ["title", "body", "tokenize='porter'"]
            create_virtual_table :labels, :fts5, [:body, :title]
        """)
        )
        self.assertEqual(
            shape.virtual,
            {
                "entries": (("title", "body"), True),
                "labels": (("body", "title"), False),
            },
        )

    def test_conventional_singulars_and_plurals_do_not_need_an_initializer(self):
        shape = read_schema(
            schema("""
            create_table :categories do |t|
            end
            create_table :people do |t|
            end
            create_table :cards do |t|
              t.references :category, foreign_key: true
              t.bigint :person_id
            end
            add_foreign_key :cards, :people
        """)
        )
        self.assertCountEqual(
            shape.keys.values(),
            [("category_id", "categories", "", ""), ("person_id", "people", "", "")],
        )

    def test_inflections_are_scoped_and_applied_in_both_directions(self):
        source = schema("""
            create_table :media do |t|
            end
            create_table :collections do |t|
              t.references :medium, index: false, foreign_key: true
            end
            create_table :shelves do |t|
              t.bigint :medium_id
            end
            add_foreign_key :shelves, :media, name: :shelf_link, on_delete: :cascade
        """)
        rules = """
            ActiveSupport::Inflector.inflections(:en) do |rule|
              rule.irregular 'medium', 'media'
              rule.acronym "CD"
            end
        """
        shape = read_schema(source, rules)
        self.assertFalse(shape.indexes)
        self.assertIn(("medium_id", "media", "", ""), shape.keys.values())
        self.assertEqual(
            shape.keys["shelves", "shelf_link"], ("medium_id", "media", "CASCADE", "")
        )
        with self.assertRaises(Unsupported):
            read_schema(source)

    def test_unsupported_input_invalidates_all_evidence_without_disclosing_it(self):
        source = schema("""
            create_table :stamps do |t|
              t.string :tag, default: "sample"
              t.index :tag, unique: true
            end
        """)
        for before, after in (
            ("[8.0]", "[9.1]"),
            (".define", "&.define"),
            ("|t|", "|t; sample|"),
            ("t.string", "sample.string"),
            ("t.string", "t&.string"),
            ('"sample"', '"#{sample}"'),
            ('"sample"', "-> { sample }"),
            ('"sample"', "sample"),
            ('"sample"', 'nil, default: "sample"'),
            ("unique: true", "where: 'sample'"),
            ("unique: true", "unique: sample"),
            ("unique: true", "unique: true, **sample"),
            (":tag, unique", ":missing, unique"),
            ("t.index", "t.index :tag\n t.index"),
            ("t.index", "t.integer :tag\n t.index"),
            ("t.index", "t.integer :n, default: 128, limit: 1\n t.index"),
            ("t.index", "t.datetime :n, precision: 7\n t.index"),
            ("t.index", "t.references :absent, foreign_key: true\n t.index"),
        ):
            with self.subTest(after=after), self.assertRaises(Unsupported) as caught:
                read_schema(source.replace(before, after))
            self.assertNotIn("sample", str(caught.exception))
        with self.assertRaises(Unsupported):
            read_schema(schema("create_table :cards do |self|\nend"))
        for suffix in ("\n__END__\nsample", "\nother", "\x00", "\x04", "\n)"):
            with self.subTest(suffix=suffix), self.assertRaises(Unsupported):
                read_schema(source + suffix)

    def test_dynamic_initializers_and_unsupported_virtual_tables(self):
        source = schema("create_virtual_table :labels, :fts5, [:term]")
        for rule in (
            "rule.acronym value",
            'rule.irregular "k", "k.*"',
            "other.action",
            'rule&.acronym "UK"',
        ):
            with self.subTest(rule=rule), self.assertRaises(Unsupported):
                read_schema(
                    source,
                    f"ActiveSupport::Inflector.inflections do |rule|\n{rule}\nend",
                )
        for fields in (
            "",
            ":id",
            ":rank",
            ":term, :term",
            '":#{term}"',
            ':term, "content=x"',
        ):
            with self.subTest(fields=fields), self.assertRaises(Unsupported):
                read_schema(source.replace(":term", fields))
