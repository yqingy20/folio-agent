"""Rebuild the frozen CSV from deterministic synthetic profiles."""

import csv
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 12, 3)
FIELDS = "order_id customer_id book_id edition status paid_usd delivered return_date receipt_date refunded_usd".split()


def rows():
    for group in range(20):
        for slot in range(5):
            oid = 1001 + group * 5 + slot
            book = (11, 1342, 98, 1661)[(slot + group) % 4]
            status = ("unshipped", "shipped", "delivered", "delivered", "delivered")[
                slot
            ]
            age = (0, 0, 8, 12, 31)[slot]
            if slot == 2 and group % 4 == 2:
                age = 30
            edition = "final-sale" if slot == 2 and group % 4 == 1 else "standard"
            delivered = TODAY - timedelta(days=age) if status == "delivered" else None
            returned = delivered + timedelta(days=2) if slot == 3 else None
            received = (
                returned + timedelta(days=2) if returned and group % 4 != 1 else None
            )
            price = (1800, 2400, 2000, 3200, 1600)[slot]
            refunded = (0, 0, 1200, 3200)[group % 4] if received else 0
            yield [
                f"O{oid}",
                f"C{group+1:03}",
                book,
                edition,
                status,
                f"{price/100:.2f}",
                delivered or "",
                returned or "",
                received or "",
                f"{refunded/100:.2f}",
            ]


if __name__ == "__main__":
    with (ROOT / "data/orders.csv").open("w", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(FIELDS)
        writer.writerows(rows())
