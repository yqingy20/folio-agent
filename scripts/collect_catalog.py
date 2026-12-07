"""Collect four public catalogue records to a new folder. Run from any directory."""

import argparse
import hashlib
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

BOOKS = {
    11: "Alice-s-Adventures-in-Wonderland",
    1342: "Pride-and-Prejudice",
    98: "A-Tale-of-Two-Cities",
    1661: "The-Adventures-of-Sherlock-Holmes",
}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    folder = p.parse_args().out
    if folder.exists():
        p.error("Choose a new folder for the snapshot.")
    records = {}
    for bid, repo in BOOKS.items():
        url = f"https://raw.githubusercontent.com/GITenberg/{repo}_{bid}/master/pg{bid}.rdf"
        with urllib.request.urlopen(url, timeout=30) as response:
            raw = response.read(2_000_001)
        if len(raw) > 2_000_000:
            raise ValueError("Unexpected record size")
        root = ET.fromstring(raw)
        book = root.find("{http://www.gutenberg.org/2009/pgterms/}ebook")
        if (
            book is None
            or book.get("{http://www.w3.org/1999/02/22-rdf-syntax-ns#}about")
            != f"ebooks/{bid}"
        ):
            raise ValueError("Catalogue identifier mismatch")
        records[bid] = raw
    folder.mkdir(parents=True)
    for bid, raw in records.items():
        name = f"pg{bid}.rdf"
        (folder / name).write_bytes(raw)
        print(hashlib.sha256(raw).hexdigest(), name)


if __name__ == "__main__":
    main()
