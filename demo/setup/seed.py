"""Prepare the local store from a single synthetic catalog."""

import secrets
from io import StringIO
from pathlib import Path


def password(path):
    if not path.exists():
        path.write_text(secrets.token_hex(24))
    return path.read_text().strip()


def prepare_mysql():
    # Only the MySQL container mounts /init. Each API gets its own password.
    init = Path("/init")
    password(init / "root.password")
    schema = Path(__file__).with_name("schema.sql").read_text()
    sql = StringIO()
    for app in ("rails", "go"):
        secret = password(Path("/") / app / "password")
        db = f"store_{app}"
        sql.write(f"CREATE DATABASE {db} CHARACTER SET utf8mb4;\nUSE {db};\n")
        sql.write(schema)
        sql.write(f"CREATE USER '{db}'@'%' IDENTIFIED BY '{secret}';\n")
        sql.write(f"GRANT SELECT ON {db}.* TO '{db}'@'%';\n")
        sql.write(f"GRANT UPDATE (price) ON {db}.products TO '{db}'@'%';\n")
        sql.write(
            f"GRANT UPDATE (revision, published) ON {db}.catalog_state TO '{db}'@'%';\n"
        )
        for table in ("favorites", "cart_items"):
            sql.write(f"GRANT INSERT, UPDATE, DELETE ON {db}.{table} TO '{db}'@'%';\n")

    # The entrypoint only loads this file for an empty data volume.
    script = init / "store.sql"
    if script.exists() and script.read_text() != sql.getvalue():
        raise RuntimeError("Store fixtures changed. Use a fresh Compose project.")
    script.write_text(sql.getvalue())


if __name__ == "__main__":
    prepare_mysql()
