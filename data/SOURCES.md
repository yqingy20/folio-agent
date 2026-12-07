# Catalogue and transaction provenance

The four RDF files in `catalog/` are public Project Gutenberg catalogue records, distributed through GITenberg. Each file includes its own CC0 metadata statement. Only work ID, title and creator enter SQLite. Customer order lookups join against these imported rows and the front end links to the source catalogue record. Simulated paper editions, prices, sales, deliveries and warehouse events are project fixtures. Folio has no merchant relationship with the catalogue.

| Work ID | Catalogue entry | Snapshot download |
|---|---|---|
| 11 | [Alice's Adventures in Wonderland](https://www.gutenberg.org/ebooks/11) | [RDF](https://raw.githubusercontent.com/GITenberg/Alice-s-Adventures-in-Wonderland_11/master/pg11.rdf) |
| 1342 | [Pride and Prejudice](https://www.gutenberg.org/ebooks/1342) | [RDF](https://raw.githubusercontent.com/GITenberg/Pride-and-Prejudice_1342/master/pg1342.rdf) |
| 98 | [A Tale of Two Cities](https://www.gutenberg.org/ebooks/98) | [RDF](https://raw.githubusercontent.com/GITenberg/A-Tale-of-Two-Cities_98/master/pg98.rdf) |
| 1661 | [The Adventures of Sherlock Holmes](https://www.gutenberg.org/ebooks/1661) | [RDF](https://raw.githubusercontent.com/GITenberg/The-Adventures-of-Sherlock-Holmes_1661/master/pg1661.rdf) |

The checked-in snapshot supports a network-free first run. To collect the same four records again, run `python scripts/collect_catalog.py --out NEW_FOLDER`. The collector checks the work IDs and reports checksums. Upstream revisions can change the bytes. The hash manifest in this directory identifies the bundled records. [Project Gutenberg catalogue documentation](https://www.gutenberg.org/ebooks/offline_catalogs.html)

The fixed store clock is December 3, 2026. Orders contain one simulated print item each. The 20 customer profiles span unshipped, shipped, eligible, final-sale, expired, open-return, partial-refund and fully refunded examples. Run `python scripts/make_fixture.py` to reproduce the CSV. The versioned store rules are authored for this simulator.
