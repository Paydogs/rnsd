"""Unit tests for analog_lxmd.py (the lxmd unsend hook), extracted from install.sh by run.sh."""
import importlib.util
import os
import tempfile
import unittest
from unittest import mock

import RNS
from RNS.vendor.configobj import ConfigObj

_spec = importlib.util.spec_from_file_location("analog_lxmd", os.environ["ANALOG_LXMD"])
hook = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hook)


class FakeDestination:
    def __init__(self):
        self.handlers = {}

    def register_request_handler(self, path, response_generator=None, allow=None, allowed_list=None,
                                 auto_compress=True):
        self.handlers[path] = (response_generator, allow)


class FakeRouter:
    """Stands in for LXMF.LXMRouter: only what enable_propagation sets up."""
    def enable_propagation(self):
        self.original_ran = True
        self.propagation_destination = FakeDestination()
        self.propagation_entries = {}
        self.autopeer = False
        self.peers = {}
        self.static_peers = []


class FakeRouterWithoutPropagation:
    pass


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.router = FakeRouter()
        self.router.enable_propagation()

    def tearDown(self):
        self.dir.cleanup()

    def store(self, tid=None):
        """Put a message on disk and in the index, laid out like lxmd's propagation_entries."""
        tid = tid or os.urandom(32)
        path = os.path.join(self.dir.name, f"{tid.hex()}_1700000000.0_0")
        with open(path, "wb") as f:
            f.write(os.urandom(16) + b"ciphertext")
        self.router.propagation_entries[tid] = [os.urandom(16), path, 1700000000.0, 26, [], [], 0]
        return tid, path


class UnsendTests(StoreTest):
    def test_deletes_stored_message(self):
        tid, path = self.store()
        self.assertIs(hook.unsend(self.router, tid), True)
        self.assertNotIn(tid, self.router.propagation_entries)
        self.assertFalse(os.path.exists(path))

    def test_unknown_id_returns_false(self):
        tid, path = self.store()
        self.assertIs(hook.unsend(self.router, os.urandom(32)), False)
        self.assertIn(tid, self.router.propagation_entries)
        self.assertTrue(os.path.exists(path))

    def test_malformed_ids_return_false(self):
        tid, path = self.store()
        for data in (None, b"", tid[:31], tid + b"\x00", "a" * 32, [tid]):
            with self.subTest(data=data):
                self.assertIs(hook.unsend(self.router, data), False)
        self.assertIn(tid, self.router.propagation_entries)
        self.assertTrue(os.path.exists(path))

    def test_missing_file_still_unsends(self):
        tid, path = self.store()
        os.unlink(path)
        self.assertIs(hook.unsend(self.router, tid), True)
        self.assertNotIn(tid, self.router.propagation_entries)

    def test_unlink_failure_keeps_message(self):
        # Losing only the index entry would let lxmd re-index the file on restart — after the
        # sender was told "deleted".
        tid, path = self.store()
        with mock.patch.object(hook.os, "unlink", side_effect=PermissionError("read-only")):
            self.assertIs(hook.unsend(self.router, tid), False)
        self.assertIn(tid, self.router.propagation_entries)
        self.assertTrue(os.path.exists(path))

    def test_refused_while_autopeer_on(self):
        # Auto-adopted peers are offered every stored ID, so any node on the mesh could delete.
        self.router.autopeer = True
        tid, path = self.store()
        self.assertIs(hook.unsend(self.router, tid), False)
        self.assertIn(tid, self.router.propagation_entries)
        self.assertTrue(os.path.exists(path))

    def test_refused_with_non_static_peer(self):
        # Peers saved while autopeer was on are reloaded even after it was switched off.
        self.router.peers = {os.urandom(16): object()}
        tid, path = self.store()
        self.assertIs(hook.unsend(self.router, tid), False)
        self.assertIn(tid, self.router.propagation_entries)
        self.assertTrue(os.path.exists(path))

    def test_allowed_with_static_peers_only(self):
        peer = os.urandom(16)
        self.router.peers = {peer: object()}
        self.router.static_peers = [peer]
        tid, path = self.store()
        self.assertIs(hook.unsend(self.router, tid), True)
        self.assertFalse(os.path.exists(path))

    def test_router_without_entries(self):
        self.assertIs(hook.unsend(object(), os.urandom(32)), False)


class InstallHookTests(StoreTest):
    def setUp(self):
        super().setUp()
        self.patched = type("PatchedRouter", (FakeRouter,), {})
        # The hook reads lxmd's own parsed config, a module global set by lxmd.main().
        self.addCleanup(setattr, hook.lxmd, "lxmd_config", hook.lxmd.lxmd_config)
        hook.lxmd.lxmd_config = ConfigObj([])

    def registered_paths(self):
        hook.install_hook(self.patched)
        router = self.patched()
        router.enable_propagation()
        self.assertTrue(router.original_ran)
        return list(router.propagation_destination.handlers)

    def test_config_no_disables_unsend(self):
        hook.lxmd.lxmd_config = ConfigObj(["[propagation]", "  analog_unsend = no"])
        self.assertEqual(self.registered_paths(), [])

    def test_config_yes_enables_unsend(self):
        hook.lxmd.lxmd_config = ConfigObj(["[propagation]", "  analog_unsend = yes"])
        self.assertEqual(self.registered_paths(), ["/analog/unsend"])

    def test_invalid_config_value_disables_unsend(self):
        # Deleting is the risky side: an operator's unclear setting must not leave it on.
        hook.lxmd.lxmd_config = ConfigObj(["[propagation]", "  analog_unsend = maybe"])
        self.assertEqual(self.registered_paths(), [])

    def test_unreadable_config_disables_unsend(self):
        # LXMF renamed or dropped its config global: the operator's choice can't be read.
        hook.lxmd.lxmd_config = None
        self.assertEqual(self.registered_paths(), [])

    def test_hook_registers_handler(self):
        self.assertIs(hook.install_hook(self.patched), True)
        router = self.patched()
        router.enable_propagation()
        self.assertTrue(router.original_ran)
        self.assertEqual(list(router.propagation_destination.handlers), ["/analog/unsend"])
        generator, allow = router.propagation_destination.handlers["/analog/unsend"]
        self.assertEqual(allow, RNS.Destination.ALLOW_ALL)

        self.router = router
        tid, path = self.store()
        self.assertIs(generator("/analog/unsend", tid, os.urandom(16), os.urandom(16), None, 0.0), True)
        self.assertFalse(os.path.exists(path))

    def test_hook_without_enable_propagation(self):
        self.assertIs(hook.install_hook(FakeRouterWithoutPropagation), False)


if __name__ == "__main__":
    unittest.main()
