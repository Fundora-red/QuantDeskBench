"""Self-test for common_l2_sdk against real standardized Level-2 CSV directories."""
import os
import sys
import unittest
from pathlib import Path

LEVEL2_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LEVEL2_ROOT))
sys.path.insert(0, str(LEVEL2_ROOT.parent / "environment/tools"))

from common_l2_sdk import (
    CONTINUOUS_SESSIONS_MS,
    iter_snapshots,
    list_symbols,
    list_trading_dates,
    load_canonical_events,
    parse_hhmmssmmm_to_ms,
)
from core import labeled


class CommonL2SDKTests(unittest.TestCase):
    def test_timestamp_conversion(self):
        self.assertEqual(parse_hhmmssmmm_to_ms("93000000"), 34200000)
        self.assertEqual(parse_hhmmssmmm_to_ms("113000000"), 41400000)
        self.assertEqual(parse_hhmmssmmm_to_ms("130000000"), 46800000)
        self.assertEqual(parse_hhmmssmmm_to_ms("145700000"), 53820000)
        with self.assertRaises(ValueError):
            parse_hhmmssmmm_to_ms("256100000")

    def test_real_security_days_first_and_last_date(self):
        dataset = Path(os.environ.get("LEVEL2_DATA_ROOT", str(LEVEL2_ROOT / "level2_1500-2000")))
        if not dataset.is_dir():
            self.skipTest("Set LEVEL2_DATA_ROOT to run the external-data integration check")
        dates = list_trading_dates(dataset)
        self.assertGreaterEqual(len(dates), 38)
        for day in (dates[0], dates[-1]):
            sz_syms = list_symbols(dataset, day, market_suffix=".SZ")
            self.assertGreater(len(sz_syms), 300)
            target = dataset / day / sz_syms[0]
            snaps = list(iter_snapshots(target, levels=10, windows_ms=((34500000, 34600000),)))
            self.assertGreater(len(snaps), 0)
            self.assertEqual(len(snaps[0]["bids"]), 10)
            self.assertEqual(len(snaps[0]["asks"]), 10)

            events, audit = load_canonical_events(
                target,
                windows_ms=((34500000, 36000000), (47100000, 48600000)),
            )
            self.assertGreater(audit["total_events"], 1000)
            self.assertEqual(audit["bs_flag_mismatched"], 0)
            self.assertEqual(audit["unit_check_failures"], 0)
            res = labeled(events)
            self.assertGreater(sum(y is not None for y in res["labels"]), 1000)


if __name__ == "__main__":
    unittest.main()
