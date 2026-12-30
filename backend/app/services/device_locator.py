"""
Device Locator - finds an SNMP device again after its IP address changed.

A router that hands out addresses can give a device a new one at any time. The
hardware (MAC) address does not change, so it is stored while the device answers
and used to look for the device on the local network when it stops answering.

This module only reads from devices. It never switches an outlet.
"""
import ipaddress
import socket
import time
from typing import Dict, List, Optional

from sqlalchemy.orm import Session

from app.crud.device import crud_device
from app.models.device import Device
from app.services.snmp_service import snmp_service
from app.utils.logger import logger

ARP_TABLE = "/proc/net/arp"
ROUTE_TABLE = "/proc/net/route"
ARP_COMPLETE = 0x2
VIRTUAL_INTERFACES = ("lo", "docker", "br-", "veth", "tailscale", "tun", "wg")
MIN_PREFIX_LENGTH = 24  # never sweep more than 254 addresses per network


def parse_arp_table(text: str) -> Dict[str, str]:
    """Return {ip: mac} for the neighbours whose hardware address is known."""
    neighbours = {}
    for line in text.splitlines()[1:]:
        fields = line.split()
        if len(fields) >= 4 and int(fields[2], 16) & ARP_COMPLETE:
            neighbours[fields[0]] = fields[3].lower()
    return neighbours


def parse_local_networks(text: str) -> List[ipaddress.IPv4Network]:
    """Return the small networks connected directly to a physical interface."""
    networks = []
    for line in text.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 8 or fields[0].startswith(VIRTUAL_INTERFACES) or fields[2] != "00000000":
            continue
        # The kernel prints these addresses in hexadecimal, last byte first.
        address, mask = (
            ipaddress.IPv4Address(bytes.fromhex(value)[::-1]) for value in (fields[1], fields[7])
        )
        network = ipaddress.IPv4Network(f"{address}/{mask}")
        if MIN_PREFIX_LENGTH <= network.prefixlen <= 30 and network not in networks:
            networks.append(network)
    return networks


class DeviceLocator:
    """Keeps the stored IP address of SNMP devices in step with the network."""

    SCAN_INTERVAL = 60.0  # seconds between two sweeps of the network
    ARP_WAIT = 2.0  # seconds for the neighbours to answer

    def __init__(self):
        self._last_scan: Optional[float] = None

    def check(self, db: Session) -> int:
        """
        Learn missing MAC addresses and follow the devices that moved.

        Returns the number of devices whose IP address was updated.
        """
        groups: Dict[tuple, List[Device]] = {}
        for device in crud_device.get_multi(db, skip=0, limit=1000):
            if device.is_snmp and device.ip:
                groups.setdefault((str(device.ip), device.mac_address), []).append(device)

        moved = 0
        for (ip, mac), devices in groups.items():
            answers = self._answers(devices[0], ip)  # also refreshes the ARP entry read below
            current_mac = self._read_arp().get(ip)
            if mac is None:
                if answers and current_mac:
                    self._save(db, devices, mac_address=current_mac)
                    logger.info(f"Hardware address of the device at {ip} learned")
            elif not answers or (current_mac and current_mac != mac):
                new_ip = self._find(devices[0], ip, mac)
                if new_ip:
                    self._save(db, devices, ip=new_ip)
                    logger.warning(f"SNMP device moved from {ip} to {new_ip}: {len(devices)} outlet(s) updated")
                    moved += len(devices)
        return moved

    def _find(self, device: Device, old_ip: str, mac: str) -> Optional[str]:
        now = time.monotonic()
        if self._last_scan is not None and now - self._last_scan < self.SCAN_INTERVAL:
            return None
        self._last_scan = now

        self._wake_neighbours()
        for ip, found in self._read_arp().items():
            if found == mac and ip != old_ip and self._answers(device, ip):
                return ip
        logger.warning(f"SNMP device last seen at {old_ip} was not found on the local network")
        return None

    @staticmethod
    def _answers(device: Device, ip: str) -> bool:
        return snmp_service.get_status(
            ip=ip,
            porta=device.snmp_outlet_number,
            community=device.community_string,
            base_oid=device.snmp_base_oid,
        ) is not None

    @staticmethod
    def _save(db: Session, devices: List[Device], **values) -> None:
        for device in devices:
            for field, value in values.items():
                setattr(device, field, value)
        try:
            db.commit()
        except Exception:
            db.rollback()
            raise

    @staticmethod
    def _read_arp() -> Dict[str, str]:
        with open(ARP_TABLE) as table:
            return parse_arp_table(table.read())

    def _wake_neighbours(self) -> None:
        """Send one empty datagram to each address, so that the kernel asks for its MAC."""
        with open(ROUTE_TABLE) as table:
            networks = parse_local_networks(table.read())
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setblocking(False)
            for network in networks:
                for host in network.hosts():
                    try:
                        sock.sendto(b"", (str(host), 9))  # port 9: discard
                    except OSError:
                        continue
                    time.sleep(0.002)
        time.sleep(self.ARP_WAIT)


device_locator = DeviceLocator()
