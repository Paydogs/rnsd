"""End-to-end: real lxmd through analog_lxmd.py, a sender uploads, unsends, the recipient checks.

Usage (from Tests/run.sh): python Tests/unsend_e2e.py WORKDIR   with ANALOG_LXMD set.
"""
import glob
import os
import socket
import subprocess
import sys
import time

import RNS
import LXMF

UNSEND_PATH = "/analog/unsend"
LIST_PATH = "/get"   # LXMPeer.MESSAGE_GET_PATH; data [None, None] lists the caller's messages

work = sys.argv[1]
failures = []


def check(name, ok, detail=""):
    print(f"[e2e] {'PASS' if ok else 'FAIL'}  {name}{'  — ' + detail if detail and not ok else ''}", flush=True)
    if not ok:
        failures.append(name)


def wait_for(condition, seconds, step=0.2):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if condition():
            return True
        time.sleep(step)
    return condition()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def rns_config(interface):
    return f"[reticulum]\n  enable_transport = No\n  share_instance = No\n\n[logging]\n  loglevel = 4\n\n[interfaces]\n{interface}"


def request(link, path, data, seconds=20):
    receipt = link.request(path, data=data, timeout=seconds)
    if not receipt or not wait_for(receipt.concluded, seconds + 5):
        return "<no response>"
    return receipt.get_response() if receipt.get_status() == RNS.RequestReceipt.READY else "<failed>"


def open_link(destination, identify_as=None):
    link = RNS.Link(destination)
    if not wait_for(lambda: link.status == RNS.Link.ACTIVE, 30):
        return None
    if identify_as:
        link.identify(identify_as)
        time.sleep(1)   # identify is a one-way packet; give it time to land before requesting
    return link


port = free_port()
write(f"{work}/server-rns/config", rns_config(
    f"  [[E2E Server]]\n    type = TCPServerInterface\n    enabled = yes\n"
    f"    listen_ip = 127.0.0.1\n    listen_port = {port}\n"))
write(f"{work}/client-rns/config", rns_config(
    f"  [[E2E Client]]\n    type = TCPClientInterface\n    enabled = yes\n"
    f"    target_host = 127.0.0.1\n    target_port = {port}\n"))
# Lowest stamp cost lxmd accepts, so the sender's proof of work stays quick. autopeer off:
# as on an Analog-only node — with it on, unsend is refused.
write(f"{work}/lxmd/config",
      "[propagation]\n  enable_node = yes\n  autopeer = no\n  propagation_stamp_cost_target = 13\n\n"
      "[lxmf]\n  display_name = e2e\n\n[logging]\n  loglevel = 4\n")

server_log = open(f"{work}/server.log", "w")
# -u: lxmd logs with print(); buffered output would be lost when the server is terminated.
server = subprocess.Popen([sys.executable, "-u", os.environ["ANALOG_LXMD"],
                           "--config", f"{work}/lxmd",
                           "--rnsconfig", f"{work}/server-rns",
                           "--propagation-node"],
                          stdout=server_log, stderr=subprocess.STDOUT)
try:
    started = time.time()
    identity_file = f"{work}/lxmd/identity"
    check("lxmd created its identity", wait_for(lambda: os.path.isfile(identity_file), 30))
    pn_identity = RNS.Identity.from_file(identity_file)
    pn_hash = RNS.Destination.hash_from_name_and_identity("lxmf.propagation", pn_identity)

    RNS.Reticulum(configdir=f"{work}/client-rns", loglevel=RNS.LOG_WARNING)

    def has_path():
        if not RNS.Transport.has_path(pn_hash):
            RNS.Transport.request_path(pn_hash)
        return RNS.Transport.has_path(pn_hash)
    check("path to the propagation node", wait_for(has_path, 30, step=2))

    router = LXMF.LXMRouter(identity=RNS.Identity(), storagepath=f"{work}/client-lxmf")
    sender = router.register_delivery_identity(RNS.Identity(), display_name="e2e sender")
    router.set_outbound_propagation_node(pn_hash)
    recipient = RNS.Identity()
    recipient_dest = RNS.Destination(recipient, RNS.Destination.OUT, RNS.Destination.SINGLE, "lxmf", "delivery")
    lxm = LXMF.LXMessage(recipient_dest, sender, "unsend me", "e2e",
                         desired_method=LXMF.LXMessage.PROPAGATED)
    router.handle_outbound(lxm)
    sent = wait_for(lambda: lxm.state in (LXMF.LXMessage.SENT, LXMF.LXMessage.FAILED), 120, step=0.5)
    check("message uploaded", sent and lxm.state == LXMF.LXMessage.SENT, f"state {lxm.state}")
    tid = lxm.transient_id
    store = f"{work}/lxmd/storage/lxmf/messagestore"
    stored = lambda: glob.glob(f"{store}/{tid.hex()}_*") if tid else []
    check("message stored on the node", wait_for(lambda: bool(stored()), 15))

    pn_dest = RNS.Destination(RNS.Identity.recall(pn_hash), RNS.Destination.OUT, RNS.Destination.SINGLE,
                              "lxmf", "propagation")
    inbox = open_link(pn_dest, identify_as=recipient)
    check("recipient link", inbox is not None)
    listed = request(inbox, LIST_PATH, [None, None])
    check("recipient is offered the message", isinstance(listed, list) and tid in listed, repr(listed))

    sender_link = open_link(pn_dest)   # deliberately not identified
    check("sender link (unidentified)", sender_link is not None)
    check("unsend → True", request(sender_link, UNSEND_PATH, tid) is True)
    check("file removed", not stored())
    check("unsend again → False", request(sender_link, UNSEND_PATH, tid) is False)
    check("malformed → False", request(sender_link, UNSEND_PATH, b"short") is False)

    listed = request(inbox, LIST_PATH, [None, None])
    check("recipient no longer offered it", isinstance(listed, list) and tid not in listed, repr(listed))
    check("lxmd still running", server.poll() is None)
    print(f"[e2e] done in {time.time() - started:.1f}s", flush=True)
finally:
    server.terminate()
    try:
        server.wait(10)
    except subprocess.TimeoutExpired:
        server.kill()
    server_log.close()

log = open(f"{work}/server.log").read()
check("log: unsend enabled", f"unsend enabled on {UNSEND_PATH}" in log)
check("log: unsent <id>", bool(tid) and f"unsent {tid.hex()[:8]}" in log)
if failures:
    print(f"[e2e] {len(failures)} failure(s); server log tail:\n" + "\n".join(log.splitlines()[-25:]))
    sys.exit(1)
print("[e2e] all passed")
