#! /bin/python3.10
"""
dho_tools.py

Small control/documentation module for Rigol DHO800/DHO900 oscilloscopes.

Goals:
- One importable module for quick experiments.
- Rich terminal output with channel-aware colors.
- PyVISA discovery and optional PyVISA transport.
- pydho800 transport for high-level waveform access.
- Direct SCPI helpers for commands that are clearer than wrapper calls.

Typical use:

    from dho_tools import DHOController, Channel

    with DHOController.from_env() as scope:
        scope.print_identity()
        scope.print_channel_table()
        scope.enable_channels(Channel.CH1, Channel.CH2)
        scope.set_channel_scale(Channel.CH1, 0.1)      # 100 mV/div
        scope.set_channel_offset(Channel.CH1, 0.0)     # 0 V offset
        scope.distribute_active_channels(apply=True)

CLI examples:

    ./dho_tools.py scan
    ./dho_tools.py status --address 192.168.0.5
    ./dho_tools.py layout --address 192.168.0.5 --apply
    ./dho_tools.py measure --address 192.168.0.5 --channels 1 2 --item VPP

Notes:
- Channels are user-facing 1..4. pydho800 internally uses 0..3; this module hides that.
- The default transport is AUTO. If an IP address and pydho800 are available, AUTO prefers pydho800 because it gives waveform access and avoids opening two raw socket connections.
- PyVISA is still used for discovery/scanning and can be forced with --transport pyvisa.
"""

from __future__ import annotations

import argparse
import math
import os
import re
import sys
from dataclasses import dataclass, field
from enum import Enum, IntEnum
from typing import Any, Iterable, Mapping, Optional, Sequence

from rich import box
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

try:
    import pyvisa
except ImportError:  # pragma: no cover - optional runtime dependency
    pyvisa = None  # type: ignore[assignment]

try:
    from pydho800.pydho800 import PYDHO800
except ImportError:  # pragma: no cover - optional runtime dependency
    PYDHO800 = None  # type: ignore[assignment]


console = Console()

RIGOL_VENDOR_ID = "0x1AB1"
DEFAULT_SCOPE_ENV = "SCOPE_ADDRESS"
DEFAULT_SOCKET_PORT = 5555
DEFAULT_TIMEOUT_MS = 5000
VERTICAL_DIVISIONS = 9.0  # DHO800/DHO900 SCPI trigger limits use +/-4.5 * vertical scale.


class DHOError(RuntimeError):
    """Base exception for this module."""


class TransportMode(str, Enum):
    AUTO = "auto"
    PYDHO = "pydho"
    PYVISA = "pyvisa"


class Coupling(str, Enum):
    DC = "DC"
    AC = "AC"
    GND = "GND"


class BandwidthLimit(str, Enum):
    OFF = "OFF"
    BW20M = "20M"


class ChannelUnit(str, Enum):
    VOLTAGE = "VOLTage"
    AMPERE = "AMPere"
    WATT = "WATT"
    UNKNOWN = "UNKNown"


class MeasurementItem(str, Enum):
    VPP = "VPP"
    VMAX = "VMAX"
    VMIN = "VMIN"
    VTOP = "VTOP"
    VBASE = "VBASe"
    VAMP = "VAMP"
    VAVG = "VAVG"
    VRMS = "VRMS"
    FREQUENCY = "FREQuency"
    PERIOD = "PERiod"
    RISE_TIME = "RTIMe"
    FALL_TIME = "FTIMe"
    POS_WIDTH = "PWIDth"
    NEG_WIDTH = "NWIDth"
    POS_DUTY = "PDUTy"
    NEG_DUTY = "NDUTy"
    OVERSHOOT = "OVERshoot"
    PRESHOOT = "PREShoot"


class Channel(IntEnum):
    CH1 = 1
    CH2 = 2
    CH3 = 3
    CH4 = 4

    @property
    def idx0(self) -> int:
        """Zero-based index used by pydho800."""
        return int(self) - 1

    @property
    def scpi(self) -> str:
        """SCPI channel source name."""
        return f"CHANnel{int(self)}"

    @property
    def short_scpi(self) -> str:
        return f"CHAN{int(self)}"

    @property
    def label(self) -> str:
        return f"CH{int(self)}"

    @property
    def style(self) -> str:
        return CHANNEL_STYLES[self]

    def text(self) -> Text:
        return Text(self.label, style=self.style)

    def markup(self) -> str:
        return f"[{self.style}]{self.label}[/]"

    @classmethod
    def from_any(cls, value: ChannelLike) -> "Channel":
        if isinstance(value, Channel):
            return value
        if isinstance(value, int):
            try:
                return cls(value)
            except ValueError as exc:
                raise ValueError(f"Invalid channel number: {value}. Expected 1, 2, 3, or 4.") from exc
        if isinstance(value, str):
            cleaned = value.strip().upper()
            cleaned = cleaned.replace("CHANNEL", "")
            cleaned = cleaned.replace("CHAN", "")
            cleaned = cleaned.replace("CH", "")
            cleaned = cleaned.strip()
            if cleaned in {"1", "2", "3", "4"}:
                return cls(int(cleaned))
        raise ValueError(f"Invalid channel: {value!r}. Expected CH1..CH4 or 1..4.")


ChannelLike = Channel | int | str

CHANNEL_STYLES: dict[Channel, str] = {
    Channel.CH1: "yellow",
    Channel.CH2: "bright_cyan",
    Channel.CH3: "magenta",
    Channel.CH4: "blue",
}


@dataclass(frozen=True)
class DiscoveredInstrument:
    resource: str
    idn: str
    is_dho: bool
    address: Optional[str] = None


@dataclass
class ChannelState:
    channel: Channel
    enabled: bool
    scale_v_per_div: float
    offset_v: float
    position_v: Optional[float] = None
    probe_ratio: Optional[float] = None
    coupling: Optional[str] = None
    bandwidth_limit: Optional[str] = None
    unit: Optional[str] = None
    inverted: Optional[bool] = None
    label: Optional[str] = None


@dataclass
class LayoutItem:
    channel: Channel
    scale_v_per_div: float
    target_div_from_center: float
    offset_v: float
    offset_limit_v: float
    expected_vpp: Optional[float] = None
    required_half_span_div: Optional[float] = None
    can_apply: bool = True
    warnings: list[str] = field(default_factory=list)


@dataclass
class LayoutPlan:
    items: list[LayoutItem]
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.warnings and all(not item.warnings for item in self.items)


def extract_ip_from_visa_resource(resource: str) -> Optional[str]:
    """Extract IP/hostname from common TCPIP VISA resource strings."""
    match = re.search(r"TCPIP\d*::([^:]+)::", resource, re.IGNORECASE)
    return match.group(1) if match else None


def is_probably_ip_or_hostname(value: str) -> bool:
    if "::" in value:
        return False
    if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", value):
        return True
    return bool(re.fullmatch(r"[A-Za-z0-9_.-]+", value))


def socket_resource(address: str, port: int = DEFAULT_SOCKET_PORT) -> str:
    return f"TCPIP0::{address}::{port}::SOCKET"


def instr_resource(address: str) -> str:
    return f"TCPIP0::{address}::INSTR"


def normalize_channels(channels: Optional[Iterable[ChannelLike]]) -> list[Channel]:
    if channels is None:
        return list(Channel)
    result: list[Channel] = []
    for ch in channels:
        parsed = Channel.from_any(ch)
        if parsed not in result:
            result.append(parsed)
    return result


def parse_cli_channels(values: Optional[Sequence[str]], *, default_all: bool = True) -> list[Channel]:
    if not values:
        return list(Channel) if default_all else []

    channels: list[Channel] = []
    for value in values:
        if value.strip().lower() == "all":
            return list(Channel)
        channels.append(Channel.from_any(value))
    return normalize_channels(channels)


def bool_to_onoff(value: bool) -> str:
    return "ON" if value else "OFF"


def parse_bool_response(value: str) -> bool:
    cleaned = value.strip().upper()
    if cleaned in {"1", "ON", "TRUE"}:
        return True
    if cleaned in {"0", "OFF", "FALSE"}:
        return False
    raise ValueError(f"Cannot parse boolean response: {value!r}")


def parse_float_response(value: str) -> float:
    cleaned = value.strip().strip('"')
    try:
        return float(cleaned)
    except ValueError as exc:
        raise ValueError(f"Cannot parse float response: {value!r}") from exc


def format_si(value: Optional[float], unit: str = "") -> str:
    if value is None:
        return "—"
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return str(value)
    if value == 0:
        return f"0 {unit}".strip()

    abs_v = abs(value)
    prefixes = [
        (1e9, "G"),
        (1e6, "M"),
        (1e3, "k"),
        (1.0, ""),
        (1e-3, "m"),
        (1e-6, "µ"),
        (1e-9, "n"),
        (1e-12, "p"),
    ]
    for factor, prefix in prefixes:
        if abs_v >= factor:
            return f"{value / factor:.4g} {prefix}{unit}".strip()
    return f"{value:.4g} {unit}".strip()


def nice_125_ceil(value: float) -> float:
    """Return the next 1-2-5 decade value >= value."""
    if value <= 0 or not math.isfinite(value):
        raise ValueError(f"Cannot calculate nice scale for {value!r}")

    decade = 10 ** math.floor(math.log10(value))
    normalized = value / decade
    for step in (1, 2, 5, 10):
        if normalized <= step:
            return step * decade
    return 10 * decade


def offset_limit_for_scale(scale_v_per_div: float) -> float:
    """
    DHO800/DHO900 vertical offset limit, according to the programming guide.

    This uses the displayed vertical scale in V/div.
    """
    s = abs(scale_v_per_div)
    if s < 500e-6:
        return 0.5
    if s <= 65e-3:
        return 1.0
    if s <= 260e-3:
        return 8.0
    if s <= 2.65:
        return 20.0
    return 100.0


def discover_visa_instruments(
    *,
    query: str = "?*",
    timeout_ms: int = DEFAULT_TIMEOUT_MS,
    only_dho: bool = False,
    out: Console = console,
) -> list[DiscoveredInstrument]:
    """Scan VISA resources and query *IDN? where possible."""
    if pyvisa is None:
        raise DHOError("pyvisa is not installed. Install it with: pip install pyvisa")

    rm = pyvisa.ResourceManager()
    resources = rm.list_resources(query)
    discovered: list[DiscoveredInstrument] = []

    for resource in resources:
        try:
            inst = rm.open_resource(resource)
            inst.timeout = timeout_ms
            if hasattr(inst, "write_termination"):
                inst.write_termination = "\n"
            if hasattr(inst, "read_termination"):
                inst.read_termination = "\n"
            idn = str(inst.query("*IDN?")).strip()
            inst.close()
        except Exception as exc:  # instrument may not support *IDN? or may be busy
            idn = f"ERROR: {exc}"

        is_dho = idn.upper().startswith("RIGOL TECHNOLOGIES,DHO")
        if only_dho and not is_dho:
            continue
        discovered.append(
            DiscoveredInstrument(
                resource=resource,
                idn=idn,
                is_dho=is_dho,
                address=extract_ip_from_visa_resource(resource),
            )
        )

    return discovered


def print_discovered_instruments(instruments: Sequence[DiscoveredInstrument], *, out: Console = console) -> None:
    table = Table(title="VISA instruments", box=box.SIMPLE_HEAVY)
    table.add_column("Resource", overflow="fold")
    table.add_column("Address")
    table.add_column("DHO?")
    table.add_column("*IDN?", overflow="fold")

    for item in instruments:
        table.add_row(
            item.resource,
            item.address or "—",
            "[green]yes[/]" if item.is_dho else "[dim]no[/]",
            escape(item.idn),
        )
    out.print(table)


class DHOController:
    """
    Rigol DHO800/DHO900 controller.

    The public methods use user-facing channel numbers: CH1..CH4.
    Direct SCPI methods are deliberately exposed through write()/query() so this module also works as live documentation.
    """

    def __init__(
        self,
        *,
        address: Optional[str] = None,
        visa_resource: Optional[str] = None,
        transport: TransportMode | str = TransportMode.AUTO,
        timeout_ms: int = DEFAULT_TIMEOUT_MS,
        port: int = DEFAULT_SOCKET_PORT,
        out: Console = console,
    ) -> None:
        self.address = address
        self.visa_resource = visa_resource
        self.transport = TransportMode(transport)
        self.timeout_ms = timeout_ms
        self.port = port
        self.out = out

        self.rm: Any = None
        self.inst: Any = None
        self.dho: Any = None
        self._dho_cm: Any = None
        self.active_transport: Optional[TransportMode] = None

    @classmethod
    def from_env(cls, env_name: str = DEFAULT_SCOPE_ENV, **kwargs: Any) -> "DHOController":
        return cls(address=os.getenv(env_name), **kwargs)

    def __enter__(self) -> "DHOController":
        return self.connect()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def connect(self) -> "DHOController":
        self._resolve_address_or_resource()

        candidates: list[TransportMode]
        if self.transport is TransportMode.AUTO:
            candidates = []
            if self.address and PYDHO800 is not None:
                candidates.append(TransportMode.PYDHO)
            candidates.append(TransportMode.PYVISA)
        else:
            candidates = [self.transport]

        last_error: Optional[Exception] = None
        for mode in candidates:
            try:
                if mode is TransportMode.PYDHO:
                    self._connect_pydho()
                elif mode is TransportMode.PYVISA:
                    self._connect_pyvisa()
                else:
                    raise DHOError(f"Unsupported transport: {mode}")
                self.active_transport = mode
                return self
            except Exception as exc:
                last_error = exc
                self.close()

        raise DHOError(f"Could not connect to scope. Last error: {last_error}")

    def close(self) -> None:
        if self._dho_cm is not None:
            try:
                self._dho_cm.__exit__(None, None, None)
            except Exception:
                pass
            self._dho_cm = None
            self.dho = None

        if self.inst is not None:
            try:
                self.inst.close()
            except Exception:
                pass
            self.inst = None

        if self.rm is not None:
            try:
                self.rm.close()
            except Exception:
                pass
            self.rm = None

        self.active_transport = None

    def _resolve_address_or_resource(self) -> None:
        if self.address and self.visa_resource is None and "::" in self.address:
            self.visa_resource = self.address
            self.address = extract_ip_from_visa_resource(self.visa_resource)

        if self.address or self.visa_resource:
            return

        env_address = os.getenv(DEFAULT_SCOPE_ENV)
        if env_address:
            if "::" in env_address:
                self.visa_resource = env_address
                self.address = extract_ip_from_visa_resource(env_address)
            else:
                self.address = env_address
            return

        if pyvisa is None:
            return

        instruments = discover_visa_instruments(timeout_ms=self.timeout_ms, only_dho=True, out=self.out)
        if instruments:
            first = instruments[0]
            self.visa_resource = first.resource
            self.address = first.address

    def _connect_pydho(self) -> None:
        if PYDHO800 is None:
            raise DHOError("pydho800 is not installed. Install it with: pip install pydho800")
        if not self.address:
            raise DHOError("pydho800 transport requires an IP address or hostname, not only a USB VISA resource.")

        self._dho_cm = PYDHO800(address=self.address, port=self.port)
        self.dho = self._dho_cm.__enter__()

    def _connect_pyvisa(self) -> None:
        if pyvisa is None:
            raise DHOError("pyvisa is not installed. Install it with: pip install pyvisa")

        self.rm = pyvisa.ResourceManager()
        resources: list[str] = []

        if self.visa_resource:
            resources.append(self.visa_resource)
        elif self.address:
            resources.extend([socket_resource(self.address, self.port), instr_resource(self.address)])
        else:
            instruments = discover_visa_instruments(timeout_ms=self.timeout_ms, only_dho=True, out=self.out)
            resources.extend(item.resource for item in instruments)

        if not resources:
            raise DHOError("No VISA resource/address available for PyVISA connection.")

        errors: list[str] = []
        for resource in resources:
            try:
                inst = self.rm.open_resource(resource)
                inst.timeout = self.timeout_ms
                if hasattr(inst, "write_termination"):
                    inst.write_termination = "\n"
                if hasattr(inst, "read_termination"):
                    inst.read_termination = "\n"
                idn = str(inst.query("*IDN?")).strip()
                if not idn.upper().startswith("RIGOL TECHNOLOGIES,DHO"):
                    inst.close()
                    errors.append(f"{resource}: unsupported *IDN? response: {idn}")
                    continue
                self.inst = inst
                self.visa_resource = resource
                self.address = self.address or extract_ip_from_visa_resource(resource)
                return
            except Exception as exc:
                errors.append(f"{resource}: {exc}")

        raise DHOError("Could not open any VISA resource:\n" + "\n".join(errors))

    # -------------------------------------------------------------------------
    # Raw SCPI access
    # -------------------------------------------------------------------------

    def write(self, command: str) -> None:
        """Send a SCPI command."""
        if self.active_transport is TransportMode.PYDHO and self.dho is not None:
            self.dho._scpi.scpiCommand(command)
            return
        if self.active_transport is TransportMode.PYVISA and self.inst is not None:
            self.inst.write(command)
            return
        raise DHOError("Scope is not connected.")

    def query(self, command: str) -> str:
        """Send a SCPI query and return stripped text."""
        if self.active_transport is TransportMode.PYDHO and self.dho is not None:
            response = self.dho._scpi.scpiQuery(command)
            return "" if response is None else str(response).strip()
        if self.active_transport is TransportMode.PYVISA and self.inst is not None:
            return str(self.inst.query(command)).strip()
        raise DHOError("Scope is not connected.")

    def query_float(self, command: str) -> float:
        return parse_float_response(self.query(command))

    def query_bool(self, command: str) -> bool:
        return parse_bool_response(self.query(command))

    def opc_wait(self) -> bool:
        """Wait until previous operations are complete."""
        return self.query("*OPC?").strip() == "1"

    def read_errors(self, *, max_errors: int = 16) -> list[str]:
        """Read and clear the scope error queue."""
        errors: list[str] = []
        for _ in range(max_errors):
            response = self.query(":SYSTem:ERRor?")
            if response.startswith("0,") or response.startswith("+0,"):
                break
            errors.append(response)
        return errors

    # -------------------------------------------------------------------------
    # Identity and run control
    # -------------------------------------------------------------------------

    def idn(self) -> str:
        return self.query("*IDN?")

    def identify(self) -> dict[str, str]:
        parts = self.idn().split(",")
        keys = ["manufacturer", "model", "serial", "firmware"]
        return {key: parts[i] if i < len(parts) else "" for i, key in enumerate(keys)}

    def print_identity(self) -> None:
        ident = self.identify()
        table = Table(title="Scope identity", box=box.SIMPLE_HEAVY)
        table.add_column("Field")
        table.add_column("Value")
        for key, value in ident.items():
            table.add_row(key, escape(value))
        table.add_row("transport", self.active_transport.value if self.active_transport else "—")
        table.add_row("address", self.address or "—")
        table.add_row("visa_resource", self.visa_resource or "—")
        self.out.print(table)

    def run(self) -> None:
        self.write(":RUN")

    def stop(self) -> None:
        self.write(":STOP")

    def single(self) -> None:
        self.write(":SINGle")

    def force_trigger(self) -> None:
        self.write(":TFORce")

    # -------------------------------------------------------------------------
    # Channel control
    # -------------------------------------------------------------------------

    def channel_enabled(self, channel: ChannelLike) -> bool:
        ch = Channel.from_any(channel)
        return self.query_bool(f":CHANnel{ch.value}:DISPlay?")

    def set_channel_enabled(self, channel: ChannelLike, enabled: bool) -> None:
        ch = Channel.from_any(channel)
        self.write(f":CHANnel{ch.value}:DISPlay {bool_to_onoff(enabled)}")

    def enable_channels(self, *channels: ChannelLike) -> None:
        for ch in normalize_channels(channels or Channel):
            self.set_channel_enabled(ch, True)

    def disable_channels(self, *channels: ChannelLike) -> None:
        for ch in normalize_channels(channels or Channel):
            self.set_channel_enabled(ch, False)

    def active_channels(self) -> list[Channel]:
        return [ch for ch in Channel if self.channel_enabled(ch)]

    def set_all_channels_enabled(self, enabled: bool) -> None:
        for ch in Channel:
            self.set_channel_enabled(ch, enabled)

    def get_channel_scale(self, channel: ChannelLike) -> float:
        ch = Channel.from_any(channel)
        return self.query_float(f":CHANnel{ch.value}:SCALe?")

    def set_channel_scale(self, channel: ChannelLike, scale_v_per_div: float) -> None:
        ch = Channel.from_any(channel)
        self.write(f":CHANnel{ch.value}:SCALe {scale_v_per_div:g}")

    def get_channel_offset(self, channel: ChannelLike) -> float:
        ch = Channel.from_any(channel)
        return self.query_float(f":CHANnel{ch.value}:OFFSet?")

    def set_channel_offset(self, channel: ChannelLike, offset_v: float) -> None:
        ch = Channel.from_any(channel)
        self.write(f":CHANnel{ch.value}:OFFSet {offset_v:g}")

    def get_channel_position(self, channel: ChannelLike) -> float:
        ch = Channel.from_any(channel)
        return self.query_float(f":CHANnel{ch.value}:POSition?")

    def set_channel_position(self, channel: ChannelLike, position_v: float) -> None:
        ch = Channel.from_any(channel)
        self.write(f":CHANnel{ch.value}:POSition {position_v:g}")

    def get_channel_probe(self, channel: ChannelLike) -> float:
        ch = Channel.from_any(channel)
        return self.query_float(f":CHANnel{ch.value}:PROBe?")

    def set_channel_probe(self, channel: ChannelLike, ratio: float) -> None:
        ch = Channel.from_any(channel)
        self.write(f":CHANnel{ch.value}:PROBe {ratio:g}")

    def get_channel_coupling(self, channel: ChannelLike) -> str:
        ch = Channel.from_any(channel)
        return self.query(f":CHANnel{ch.value}:COUPling?")

    def set_channel_coupling(self, channel: ChannelLike, coupling: Coupling | str) -> None:
        ch = Channel.from_any(channel)
        mode = Coupling(coupling).value
        self.write(f":CHANnel{ch.value}:COUPling {mode}")

    def get_channel_bandwidth_limit(self, channel: ChannelLike) -> str:
        ch = Channel.from_any(channel)
        return self.query(f":CHANnel{ch.value}:BWLimit?")

    def set_channel_bandwidth_limit(self, channel: ChannelLike, limit: BandwidthLimit | str) -> None:
        ch = Channel.from_any(channel)
        bw = BandwidthLimit(limit).value
        self.write(f":CHANnel{ch.value}:BWLimit {bw}")

    def get_channel_units(self, channel: ChannelLike) -> str:
        ch = Channel.from_any(channel)
        return self.query(f":CHANnel{ch.value}:UNITs?")

    def set_channel_units(self, channel: ChannelLike, unit: ChannelUnit | str) -> None:
        ch = Channel.from_any(channel)
        units = ChannelUnit(unit).value
        self.write(f":CHANnel{ch.value}:UNITs {units}")

    def get_channel_invert(self, channel: ChannelLike) -> bool:
        ch = Channel.from_any(channel)
        return self.query_bool(f":CHANnel{ch.value}:INVert?")

    def set_channel_invert(self, channel: ChannelLike, enabled: bool) -> None:
        ch = Channel.from_any(channel)
        self.write(f":CHANnel{ch.value}:INVert {bool_to_onoff(enabled)}")

    def set_channel_label(self, channel: ChannelLike, label: str, *, show: bool = True) -> None:
        ch = Channel.from_any(channel)
        safe = label.replace('"', "'")
        self.write(f':CHANnel{ch.value}:LABel:CONTent "{safe}"')
        self.write(f":CHANnel{ch.value}:LABel:SHOW {bool_to_onoff(show)}")

    def get_channel_label(self, channel: ChannelLike) -> str:
        ch = Channel.from_any(channel)
        return self.query(f":CHANnel{ch.value}:LABel:CONTent?").strip('"')

    def for_channels(self, channels: Iterable[ChannelLike], method_name: str, *args: Any, **kwargs: Any) -> None:
        """
        Call a channel method for several channels.

        Example:
            scope.for_channels([1, 2, 3], "set_channel_coupling", Coupling.DC)
        """
        method = getattr(self, method_name)
        for ch in normalize_channels(channels):
            method(ch, *args, **kwargs)

    # -------------------------------------------------------------------------
    # Timebase and acquisition
    # -------------------------------------------------------------------------

    def get_timebase_scale(self) -> float:
        return self.query_float(":TIMebase:SCALe?")

    def set_timebase_scale(self, seconds_per_div: float) -> None:
        self.write(f":TIMebase:SCALe {seconds_per_div:g}")

    def get_memory_depth(self) -> str:
        return self.query(":ACQuire:MDEPth?")

    def set_memory_depth(self, depth: str) -> None:
        """Set acquisition memory depth, e.g. AUTO, 10k, 100k, 1M, 10M."""
        self.write(f":ACQuire:MDEPth {depth}")

    # -------------------------------------------------------------------------
    # Measurements and waveform access
    # -------------------------------------------------------------------------

    def measure(self, channel: ChannelLike, item: MeasurementItem | str = MeasurementItem.VPP) -> float:
        ch = Channel.from_any(channel)
        measurement = MeasurementItem(item).value
        value = self.query_float(f":MEASure:ITEM? {measurement},{ch.scpi}")
        if abs(value) >= 9.9e37:
            return math.nan
        return value

    def measure_many(
        self,
        channels: Optional[Iterable[ChannelLike]] = None,
        *,
        item: MeasurementItem | str = MeasurementItem.VPP,
    ) -> dict[Channel, float]:
        selected = normalize_channels(channels) if channels is not None else self.active_channels()
        return {ch: self.measure(ch, item=item) for ch in selected}

    def query_waveform(self, channels: Iterable[ChannelLike]) -> dict[str, Any]:
        """
        Query waveform data through pydho800 and normalize keys to ch1/ch2/ch3/ch4.

        Requires pydho800 as the active transport. This is intentional: opening PyVISA and pydho800
        against the same raw TCP socket at the same time is asking for flaky behavior.
        """
        if self.active_transport is not TransportMode.PYDHO or self.dho is None:
            raise DHOError("query_waveform() requires transport='pydho' so pydho800 owns the connection.")

        selected = normalize_channels(channels)
        raw = self.dho.query_waveform(tuple(ch.idx0 for ch in selected))

        result: dict[str, Any] = {"x": raw["x"]}
        if len(selected) == 1 and "y" in raw:
            result[f"ch{selected[0].value}"] = raw["y"]
            return result

        for ch in selected:
            key = f"y{ch.idx0}"
            if key in raw:
                result[f"ch{ch.value}"] = raw[key]
        return result

    # -------------------------------------------------------------------------
    # State display
    # -------------------------------------------------------------------------

    def snapshot_channel_state(self, channel: ChannelLike) -> ChannelState:
        ch = Channel.from_any(channel)

        def safe(call: Any, default: Any = None) -> Any:
            try:
                return call()
            except Exception:
                return default

        return ChannelState(
            channel=ch,
            enabled=safe(lambda: self.channel_enabled(ch), False),
            scale_v_per_div=safe(lambda: self.get_channel_scale(ch), math.nan),
            offset_v=safe(lambda: self.get_channel_offset(ch), math.nan),
            position_v=safe(lambda: self.get_channel_position(ch)),
            probe_ratio=safe(lambda: self.get_channel_probe(ch)),
            coupling=safe(lambda: self.get_channel_coupling(ch)),
            bandwidth_limit=safe(lambda: self.get_channel_bandwidth_limit(ch)),
            unit=safe(lambda: self.get_channel_units(ch)),
            inverted=safe(lambda: self.get_channel_invert(ch)),
            label=safe(lambda: self.get_channel_label(ch)),
        )

    def snapshot_all_channels(self) -> list[ChannelState]:
        return [self.snapshot_channel_state(ch) for ch in Channel]

    def print_channel_table(self) -> None:
        table = Table(title="DHO channel state", box=box.SIMPLE_HEAVY)
        table.add_column("Channel")
        table.add_column("On")
        table.add_column("Scale")
        table.add_column("Offset")
        table.add_column("Position")
        table.add_column("Probe")
        table.add_column("Coupling")
        table.add_column("BW limit")
        table.add_column("Unit")
        table.add_column("Invert")
        table.add_column("Label", overflow="fold")

        for state in self.snapshot_all_channels():
            table.add_row(
                state.channel.text(),
                "[green]yes[/]" if state.enabled else "[dim]no[/]",
                format_si(state.scale_v_per_div, "V/div"),
                format_si(state.offset_v, "V"),
                format_si(state.position_v, "V"),
                "—" if state.probe_ratio is None else f"{state.probe_ratio:g}×",
                state.coupling or "—",
                state.bandwidth_limit or "—",
                state.unit or "—",
                "yes" if state.inverted else "no" if state.inverted is not None else "—",
                escape(state.label or ""),
            )

        self.out.print(table)

    def print_measurements(
        self,
        channels: Optional[Iterable[ChannelLike]] = None,
        *,
        item: MeasurementItem | str = MeasurementItem.VPP,
    ) -> None:
        selected = normalize_channels(channels) if channels is not None else self.active_channels()
        measurement = MeasurementItem(item)

        table = Table(title=f"Measurement: {measurement.name}", box=box.SIMPLE_HEAVY)
        table.add_column("Channel")
        table.add_column("Value")

        for ch in selected:
            value = self.measure(ch, measurement)
            table.add_row(ch.text(), format_si(value, ""))

        self.out.print(table)

    # -------------------------------------------------------------------------
    # Auto-scale and vertical layout helpers
    # -------------------------------------------------------------------------

    def auto_scale_channel_by_vpp(
        self,
        channel: ChannelLike,
        *,
        target_divisions: float = 5.5,
        min_scale: float = 500e-6,
        max_scale: float = 10.0,
    ) -> float:
        """
        Measure VPP and choose a 1-2-5 vertical scale so the waveform occupies target_divisions.

        Returns the scale applied in V/div.
        """
        ch = Channel.from_any(channel)
        vpp = self.measure(ch, MeasurementItem.VPP)
        if not math.isfinite(vpp) or vpp <= 0:
            raise DHOError(f"Cannot auto-scale {ch.label}: invalid VPP measurement {vpp!r}")

        ideal = vpp / target_divisions
        scale = max(min_scale, min(max_scale, nice_125_ceil(ideal)))
        self.set_channel_scale(ch, scale)
        return scale

    def auto_scale_active_by_vpp(self, *, target_divisions: float = 5.5) -> dict[Channel, float]:
        applied: dict[Channel, float] = {}
        for ch in self.active_channels():
            applied[ch] = self.auto_scale_channel_by_vpp(ch, target_divisions=target_divisions)
        return applied

    def plan_vertical_distribution(
        self,
        channels: Optional[Iterable[ChannelLike]] = None,
        *,
        center_voltage: float | Mapping[ChannelLike, float] = 0.0,
        expected_vpp: Optional[Mapping[ChannelLike, float]] = None,
        measure_vpp: bool = False,
        divisions: float = VERTICAL_DIVISIONS,
        edge_margin_div: float = 0.75,
        guard_div: float = 0.25,
        min_center_separation_div: float = 1.0,
    ) -> LayoutPlan:
        """
        Calculate channel offsets that spread active traces vertically.

        The target is evenly spaced zero/reference lines across the screen. The offset is computed using:

            offset = target_div_from_center * scale_v_per_div - center_voltage

        A positive target_div_from_center means above the center graticule.

        The function warns instead of failing when spacing is physically poor or offset limits are exceeded.
        """
        selected = normalize_channels(channels) if channels is not None else self.active_channels()
        warnings: list[str] = []
        items: list[LayoutItem] = []

        if not selected:
            return LayoutPlan(items=[], warnings=["No active/selected channels to distribute."])

        selected.sort(key=int)
        n = len(selected)
        usable_span = divisions - 2 * edge_margin_div
        if usable_span <= 0:
            return LayoutPlan(items=[], warnings=["edge_margin_div leaves no usable vertical span."])

        if n == 1:
            target_divs = [0.0]
        else:
            step = usable_span / (n - 1)
            top = usable_span / 2.0
            target_divs = [top - i * step for i in range(n)]
            if step < min_center_separation_div:
                warnings.append(
                    f"Center separation is only {step:.2f} div. Readouts/traces may crowd each other."
                )

        measured_vpp: dict[Channel, float] = {}
        if measure_vpp:
            for ch in selected:
                try:
                    measured_vpp[ch] = self.measure(ch, MeasurementItem.VPP)
                except Exception as exc:
                    warnings.append(f"Could not measure VPP for {ch.label}: {exc}")

        for ch, target_div in zip(selected, target_divs):
            scale = self.get_channel_scale(ch)

            if isinstance(center_voltage, Mapping):
                cv = float(center_voltage.get(ch, center_voltage.get(ch.value, 0.0)))  # type: ignore[arg-type]
            else:
                cv = float(center_voltage)

            offset_v = target_div * scale - cv
            limit = offset_limit_for_scale(scale)

            item_warnings: list[str] = []
            can_apply = True

            if abs(offset_v) > limit:
                can_apply = False
                item_warnings.append(
                    f"Calculated offset {format_si(offset_v, 'V')} exceeds offset limit ±{format_si(limit, 'V')} "
                    f"at scale {format_si(scale, 'V/div')}."
                )

            vpp: Optional[float] = None
            if expected_vpp is not None:
                raw = expected_vpp.get(ch, expected_vpp.get(ch.value))  # type: ignore[arg-type]
                vpp = None if raw is None else float(raw)
            elif measure_vpp and ch in measured_vpp:
                vpp = measured_vpp[ch]

            required_half_span_div: Optional[float] = None
            if vpp is not None and math.isfinite(vpp) and vpp > 0:
                required_half_span_div = (vpp / scale) / 2.0 + guard_div
                max_half_span_from_edges = (divisions / 2.0) - edge_margin_div - abs(target_div)
                if required_half_span_div > max_half_span_from_edges:
                    item_warnings.append(
                        f"Expected/measured VPP needs about {required_half_span_div:.2f} div half-span around the target, "
                        f"but only {max_half_span_from_edges:.2f} div is available before margin. Waveform may clip."
                    )

            items.append(
                LayoutItem(
                    channel=ch,
                    scale_v_per_div=scale,
                    target_div_from_center=target_div,
                    offset_v=offset_v,
                    offset_limit_v=limit,
                    expected_vpp=vpp,
                    required_half_span_div=required_half_span_div,
                    can_apply=can_apply,
                    warnings=item_warnings,
                )
            )

        return LayoutPlan(items=items, warnings=warnings)

    def print_layout_plan(self, plan: LayoutPlan) -> None:
        table = Table(title="Vertical layout plan", box=box.SIMPLE_HEAVY)
        table.add_column("Channel")
        table.add_column("Scale")
        table.add_column("Target")
        table.add_column("Offset to set")
        table.add_column("Offset limit")
        table.add_column("VPP")
        table.add_column("Apply?")
        table.add_column("Warnings", overflow="fold")

        for item in plan.items:
            warnings = "\n".join(item.warnings) if item.warnings else ""
            table.add_row(
                item.channel.text(),
                format_si(item.scale_v_per_div, "V/div"),
                f"{item.target_div_from_center:+.2f} div",
                format_si(item.offset_v, "V"),
                f"±{format_si(item.offset_limit_v, 'V')}",
                format_si(item.expected_vpp, "V") if item.expected_vpp is not None else "—",
                "[green]yes[/]" if item.can_apply else "[yellow]no[/]",
                escape(warnings),
            )

        self.out.print(table)

        for warning in plan.warnings:
            self.out.print(f"[yellow]Warning:[/] {escape(warning)}")
        for item in plan.items:
            for warning in item.warnings:
                self.out.print(f"[yellow]Warning {item.channel.markup()}:[/] {escape(warning)}")

    def distribute_active_channels(
        self,
        channels: Optional[Iterable[ChannelLike]] = None,
        *,
        apply: bool = False,
        center_voltage: float | Mapping[ChannelLike, float] = 0.0,
        expected_vpp: Optional[Mapping[ChannelLike, float]] = None,
        measure_vpp: bool = False,
        edge_margin_div: float = 0.75,
        guard_div: float = 0.25,
        print_plan: bool = True,
    ) -> LayoutPlan:
        plan = self.plan_vertical_distribution(
            channels,
            center_voltage=center_voltage,
            expected_vpp=expected_vpp,
            measure_vpp=measure_vpp,
            edge_margin_div=edge_margin_div,
            guard_div=guard_div,
        )

        if print_plan:
            self.print_layout_plan(plan)

        if apply:
            for item in plan.items:
                if item.can_apply:
                    self.set_channel_offset(item.channel, item.offset_v)
                else:
                    self.out.print(
                        f"[yellow]Skipping {item.channel.markup()} offset because the planned value is outside scope limits.[/]"
                    )
            self.opc_wait()

        return plan


# -----------------------------------------------------------------------------
# CLI
# -----------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Rigol DHO800/DHO900 helper module/CLI using rich, PyVISA, pydho800, and SCPI.",
    )
    parser.add_argument("--address", "-a", help="Scope IP/hostname or VISA resource. Defaults to SCOPE_ADDRESS or scan.")
    parser.add_argument("--visa-resource", help="Explicit VISA resource, e.g. TCPIP0::192.168.0.5::5555::SOCKET")
    parser.add_argument(
        "--transport",
        choices=[mode.value for mode in TransportMode],
        default=TransportMode.AUTO.value,
        help="Connection transport. auto prefers pydho800 when an IP address is available.",
    )
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_MS, help="Timeout in milliseconds.")

    sub = parser.add_subparsers(dest="command", required=True)

    scan = sub.add_parser("scan", help="Scan VISA resources and query *IDN?.")
    scan.add_argument("--only-dho", action="store_true", help="Only show DHO800/DHO900-like instruments.")

    sub.add_parser("id", help="Print scope identity.")
    sub.add_parser("status", help="Print channel state table.")

    enable = sub.add_parser("enable", help="Enable channels.")
    enable.add_argument("channels", nargs="+", help="Channels: 1 2 3 4, CH1, or all.")

    disable = sub.add_parser("disable", help="Disable channels.")
    disable.add_argument("channels", nargs="+", help="Channels: 1 2 3 4, CH1, or all.")

    layout = sub.add_parser("layout", help="Distribute active/selected channels vertically.")
    layout.add_argument("--channels", nargs="*", help="Channels to distribute. Defaults to active channels.")
    layout.add_argument("--apply", action="store_true", help="Actually write calculated offsets to the scope.")
    layout.add_argument("--measure-vpp", action="store_true", help="Measure VPP and warn if the waveform may clip.")
    layout.add_argument("--margin", type=float, default=0.75, help="Edge margin in vertical divisions.")
    layout.add_argument("--guard", type=float, default=0.25, help="Extra guard in divisions around expected/measured traces.")

    measure = sub.add_parser("measure", help="Measure selected channels.")
    measure.add_argument("--channels", nargs="*", help="Channels. Defaults to active channels.")
    measure.add_argument("--item", default="VPP", choices=[item.name for item in MeasurementItem])

    autoscale = sub.add_parser("autoscale", help="Auto-scale active/selected channels from measured VPP.")
    autoscale.add_argument("--channels", nargs="*", help="Channels. Defaults to active channels.")
    autoscale.add_argument("--target-divisions", type=float, default=5.5)

    sub.add_parser("run", help="Set scope running.")
    sub.add_parser("stop", help="Stop acquisition.")
    sub.add_parser("single", help="Single acquisition.")
    sub.add_parser("force", help="Force trigger.")

    return parser


def controller_from_args(args: argparse.Namespace) -> DHOController:
    address = args.address
    visa_resource = args.visa_resource

    if address and "::" in address and visa_resource is None:
        visa_resource = address
        address = extract_ip_from_visa_resource(address)

    return DHOController(
        address=address,
        visa_resource=visa_resource,
        transport=args.transport,
        timeout_ms=args.timeout,
        out=console,
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "scan":
        instruments = discover_visa_instruments(timeout_ms=args.timeout, only_dho=args.only_dho)
        print_discovered_instruments(instruments)
        return 0

    try:
        with controller_from_args(args) as scope:
            if args.command == "id":
                scope.print_identity()
            elif args.command == "status":
                scope.print_identity()
                scope.print_channel_table()
            elif args.command == "enable":
                scope.enable_channels(*parse_cli_channels(args.channels))
                scope.print_channel_table()
            elif args.command == "disable":
                scope.disable_channels(*parse_cli_channels(args.channels))
                scope.print_channel_table()
            elif args.command == "layout":
                channels = parse_cli_channels(args.channels, default_all=False) if args.channels else None
                scope.distribute_active_channels(
                    channels,
                    apply=args.apply,
                    measure_vpp=args.measure_vpp,
                    edge_margin_div=args.margin,
                    guard_div=args.guard,
                )
            elif args.command == "measure":
                channels = parse_cli_channels(args.channels, default_all=False) if args.channels else None
                item = MeasurementItem[args.item]
                scope.print_measurements(channels, item=item)
            elif args.command == "autoscale":
                channels = parse_cli_channels(args.channels, default_all=False) if args.channels else scope.active_channels()
                table = Table(title="Auto-scale results", box=box.SIMPLE_HEAVY)
                table.add_column("Channel")
                table.add_column("Applied scale")
                for ch in channels:
                    scale = scope.auto_scale_channel_by_vpp(ch, target_divisions=args.target_divisions)
                    table.add_row(ch.text(), format_si(scale, "V/div"))
                console.print(table)
            elif args.command == "run":
                scope.run()
            elif args.command == "stop":
                scope.stop()
            elif args.command == "single":
                scope.single()
            elif args.command == "force":
                scope.force_trigger()
            else:
                parser.error(f"Unknown command: {args.command}")
    except Exception as exc:
        console.print(Panel.fit(f"[red]Error:[/] {escape(str(exc))}", border_style="red"))
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
