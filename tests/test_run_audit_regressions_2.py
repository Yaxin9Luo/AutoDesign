from __future__ import annotations

import errno
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from autodesign import video_pointer_transaction as video_pointer_transaction_module
from autodesign.tools.finalize import finalize
from tests.test_video_runner_finalize import _context, _install_passed_delivery


class VideoPointerForwardFailureTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "uses the POSIX dir-fd rename seam")
    def test_non_conflict_publish_error_restores_prior_pointer(self) -> None:
        prior = b'{"sentinel":"prior"}\n'
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "video-run"
            ctx = _context(run_dir)
            _install_passed_delivery(ctx)
            pointer = run_dir / "final" / "video_delivery.json"
            pointer.parent.mkdir()
            pointer.write_bytes(prior)
            real_move = video_pointer_transaction_module._atomic_no_replace_rename
            failed = False

            def fail_publish(parent, source, destination):
                nonlocal failed
                if (
                    not failed
                    and os.fspath(destination) == pointer.name
                    and os.fspath(source).endswith(".new")
                ):
                    failed = True
                    raise OSError(errno.EIO, "injected publish I/O error")
                return real_move(parent, source, destination)

            with patch.object(
                video_pointer_transaction_module,
                "_atomic_no_replace_rename",
                side_effect=fail_publish,
            ):
                result = finalize({}, ctx=ctx)

            self.assertTrue(failed, "publish rename was not reached")
            self.assertEqual(result.status, "error")
            self.assertTrue(pointer.is_file(), "delivery pointer was left absent")
            self.assertEqual(pointer.read_bytes(), prior)


if __name__ == "__main__":
    unittest.main()
