"""Tests for finding an SNMP device again after its IP address changed."""
from types import SimpleNamespace

import pytest

from app.models.enums import DeviceType
from app.services import device_locator as module
from app.services.device_locator import DeviceLocator, parse_arp_table, parse_local_networks

MAC = "02:00:00:00:00:01"
OTHER_MAC = "02:00:00:00:00:02"
OLD_IP = "192.0.2.94"
NEW_IP = "192.0.2.95"

ARP = """IP address       HW type     Flags       HW address            Mask     Device
192.0.2.95       0x1         0x2         02:00:00:00:00:01     *        eth0
192.0.2.94       0x1         0x0         00:00:00:00:00:00     *        eth0
192.0.2.7        0x1         0x2         02:00:00:00:00:0A     *        eth0
"""

ROUTES = """Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\tMTU\tWindow\tIRTT
eth0\t00000000\t010200C0\t0003\t0\t0\t0\t00000000\t0\t0\t0
eth0\t000200C0\t00000000\t0001\t0\t0\t0\t00FFFFFF\t0\t0\t0
docker0\t000011AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0
br-abc\t006433C6\t00000000\t0001\t0\t0\t0\t00FFFFFF\t0\t0\t0
eth1\t0000000A\t00000000\t0001\t0\t0\t0\t000000FF\t0\t0\t0
"""


class FakeSession:
    def __init__(self):
        self.commits = 0

    def commit(self):
        self.commits += 1

    def rollback(self):
        pass


class FakeSNMP:
    """Answers only at the given addresses, and fails the test on any write."""

    def __init__(self, *reachable):
        self.reachable = set(reachable)
        self.reads = []

    def get_status(self, ip, porta, community, base_oid):
        self.reads.append(ip)
        return False if ip in self.reachable else None

    def ligar(self, **_):
        pytest.fail("the locator must never switch an outlet")

    desligar = ligar


def outlet(number, ip=OLD_IP, mac=MAC, type_=DeviceType.SNMP):
    return SimpleNamespace(
        name=f"Outlet {number}", type=type_, is_snmp=type_ == DeviceType.SNMP, ip=ip, mac_address=mac,
        snmp_outlet_number=number, community_string="test", snmp_base_oid=".1.2.3",
    )


@pytest.fixture
def setup(monkeypatch):
    def build(devices, arp, *reachable):
        snmp = FakeSNMP(*reachable)
        monkeypatch.setattr(module, "snmp_service", snmp)
        monkeypatch.setattr(module.crud_device, "get_multi", lambda db, skip, limit: devices)
        locator = DeviceLocator()
        scans = []
        monkeypatch.setattr(locator, "_read_arp", lambda: arp)
        monkeypatch.setattr(locator, "_wake_neighbours", lambda: scans.append(1))
        return locator, FakeSession(), snmp, scans
    return build


def test_arp_table_ignores_incomplete_entries_and_normalises_case():
    assert parse_arp_table(ARP) == {NEW_IP: MAC, "192.0.2.7": "02:00:00:00:00:0a"}


def test_local_networks_skip_routes_containers_and_large_networks():
    assert [str(n) for n in parse_local_networks(ROUTES)] == ["192.0.2.0/24"]


def test_learns_the_mac_while_the_device_answers(setup):
    devices = [outlet(1, mac=None), outlet(2, mac=None)]
    locator, db, _, scans = setup(devices, {OLD_IP: MAC}, OLD_IP)
    assert locator.check(db) == 0
    assert {d.mac_address for d in devices} == {MAC}
    assert scans == []


def test_does_not_learn_from_a_device_that_does_not_answer(setup):
    devices = [outlet(1, mac=None)]
    locator, db, _, _ = setup(devices, {OLD_IP: OTHER_MAC})
    locator.check(db)
    assert devices[0].mac_address is None


def test_moves_every_outlet_to_the_new_address(setup):
    devices = [outlet(1), outlet(2), outlet(3)]
    locator, db, _, scans = setup(devices, {NEW_IP: MAC}, NEW_IP)
    assert locator.check(db) == 3
    assert {d.ip for d in devices} == {NEW_IP}
    assert db.commits == 1 and scans == [1]


def test_stale_arp_entry_does_not_hide_the_new_address(setup):
    devices = [outlet(1)]
    locator, db, _, _ = setup(devices, {OLD_IP: MAC, NEW_IP: MAC}, NEW_IP)
    assert locator.check(db) == 1
    assert devices[0].ip == NEW_IP


def test_keeps_the_address_when_the_candidate_does_not_answer_snmp(setup):
    devices = [outlet(1)]
    locator, db, _, _ = setup(devices, {NEW_IP: MAC})
    assert locator.check(db) == 0
    assert devices[0].ip == OLD_IP and db.commits == 0


def test_another_device_that_took_the_old_address_is_not_used(setup):
    devices = [outlet(1)]
    locator, db, _, _ = setup(devices, {OLD_IP: OTHER_MAC, NEW_IP: MAC}, OLD_IP, NEW_IP)
    assert locator.check(db) == 1
    assert devices[0].ip == NEW_IP and devices[0].mac_address == MAC


def test_healthy_device_is_not_scanned(setup):
    locator, db, _, scans = setup([outlet(1)], {OLD_IP: MAC}, OLD_IP)
    assert locator.check(db) == 0
    assert scans == []


def test_scan_is_not_repeated_on_every_cycle(setup):
    locator, db, _, scans = setup([outlet(1)], {})
    locator.check(db)
    locator.check(db)
    assert scans == [1]


def test_devices_of_other_types_are_ignored(setup):
    locator, db, snmp, scans = setup([outlet(1, type_=DeviceType.TUYA)], {})
    assert locator.check(db) == 0
    assert snmp.reads == [] and scans == []
