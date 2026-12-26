"""Quota persistence/concurrency and hostile upload regression tests (no financial data)."""
import base64
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest

from validation_service import initialize_state, reserve_query, unpack_submission
from sandbox import InvalidSubmission, InfrastructureError
from grade import _verify_seals


class ValidationBoundaryTests(unittest.TestCase):
    def test_validation_uses_only_public_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = []
            for split in ("train", "validation"):
                folder = root / "sandbox" / ("public_" + split)
                folder.mkdir(parents=True)
                (folder / "day.gz").write_bytes(b"sample")
                files.append(dict(split=split, path="day.gz", sha256=hashlib.sha256(b"sample").hexdigest()))
            (root / "validation_context.json").write_text(json.dumps({"files": files}))
            _verify_seals(root / "tests", {}, split="validation", root=root)
            (root / "sandbox/public_validation/day.gz").write_bytes(b"changed")
            with self.assertRaises(InfrastructureError):
                _verify_seals(root / "tests", {}, split="validation", root=root)

    def test_atomic_quota_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'state.sqlite'
            initialize_state(db)
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(lambda _: reserve_query(db), range(32)))
            self.assertEqual(sorted(x for x in results if x is not None), list(range(1, 21)))
            self.assertEqual(results.count(None), 12)
            self.assertIsNone(reserve_query(db))  # reopens persisted state
            with self.assertRaises(FileExistsError):
                initialize_state(db)

    def test_missing_state_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(Exception):
                reserve_query(Path(tmp) / 'missing.sqlite')

    def test_cannot_choose_identity_or_quota(self):
        with tempfile.TemporaryDirectory() as tmp:
            for key in ('quota', 'trial_id', 'data_root', 'split'):
                with self.assertRaises(InvalidSubmission):
                    unpack_submission({'files': {}, key: 'anything'}, Path(tmp))

    def test_path_traversal_and_absolute_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ('../model.py', '/model.py', 'a/../model.py', 'a\\model.py'):
                with self.assertRaises(InvalidSubmission):
                    unpack_submission({'files': {name: base64.b64encode(b'pass').decode()}}, Path(tmp))

    def test_upload_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            content = b'class Model: pass\n'
            unpack_submission({'files': {'model.py': base64.b64encode(content).decode()}}, Path(tmp))
            self.assertEqual((Path(tmp) / 'model.py').read_bytes(), content)


if __name__ == '__main__':
    unittest.main()
