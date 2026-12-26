"""Run an older target app from a process using the newer Rails bundle."""

import os
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from equivalence.execute import rails_run
from equivalence.link import verify_rails

APP = Path(__file__).resolve().parents[1] / "apps/rails"
BUNDLES = APP.parents[2] / "gemfiles"


def check():
    parent = Path(os.environ["BUNDLE_GEMFILE"]).resolve()
    if parent != BUNDLES / "rails_8_1.gemfile":
        raise RuntimeError("Start the launcher check under the Rails 8.1 bundle")
    with TemporaryDirectory() as directory:
        root = shutil.copytree(APP, Path(directory) / "app")
        for suffix in ("", ".lock"):
            shutil.copyfile(
                BUNDLES / ("rails_8_0.gemfile" + suffix), root / ("Gemfile" + suffix)
            )
        with (root / "config/environment.rb").open("a") as config:
            config.write(
                "\nraise Rails.version unless Rails.version.start_with?('8.0.')\n"
            )
        (response,) = rails_run(root, ["/quotes/4"])
        if response["status"] != 200:
            raise RuntimeError("Request failed in the target bundle")
        entry = {"label": "GET /quotes/:units", "handler": "show", "definitions": {}}
        if verify_rails(root, [entry]) != [None]:
            raise RuntimeError("Could not verify the route in the target bundle")
    print("Both launchers selected Rails 8.0 from a Rails 8.1 parent")


if __name__ == "__main__":
    check()
