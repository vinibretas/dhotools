# `dho_tools.py` Documentation

A small reusable Python module and command-line helper for controlling a Rigol DHO800/DHO900 oscilloscope using **PyVISA**, **pydho800**, and direct **SCPI** commands.

The main purpose is not only automation. It is also meant to be a live reference file: when you forget how to query a measurement, enable channels, fetch waveform data, or distribute traces vertically, you can import this module and write a quick script without digging through the programming guide again.


## Acknowledgments

This project is inspired by and built using [`pydho800`](https://github.com/MasterJubei/pydho800), also available on [PyPI](https://pypi.org/project/pydho800/). `pydho800` provides a simple Python interface for controlling and querying Rigol DHOxxx oscilloscopes, including waveform retrieval support, and it saved this project from having to manually “Pythonize” every SCPI command from scratch. :contentReference[oaicite:0]{index=0}

In practice, this module is not meant to replace `pydho800`; it builds around it. The goal is to add a personal, workflow-oriented layer for quick experiments, Rich-formatted terminal output, channel-aware helpers, common DHO804 setup routines, and direct SCPI access when lower-level control is useful.

---

## 1. Design goals

`dho_tools.py` is built around these goals:

1. **Fast experiments**: import one controller class and start controlling the scope.
2. **Low-friction scripting**: common operations are methods, not raw string commands.
3. **Direct SCPI escape hatch**: `write()` and `query()` remain exposed for anything not wrapped yet.
4. **Rich terminal output**: tables, panels, and colored channel labels.
5. **Channel-aware UX**: `CH1`, `CH2`, `CH3`, and `CH4` are styled using the scope-like channel colors.
6. **Safe-ish layout automation**: vertical distribution warns instead of blindly applying impossible offsets.
7. **Dual transport support**:

   * `pydho800` for waveform-oriented scope access.
   * `pyvisa` for discovery and direct VISA resource access.

---

## 2. Dependencies

Install the runtime dependencies in your virtual environment:

```bash
python3 -m pip install rich pyvisa pydho800 python-dotenv
```

Optional, depending on your VISA backend setup:

```bash
python3 -m pip install pyvisa-py
```

For Ethernet use with the Rigol DHO804, you usually want the scope on the same network as your computer and reachable by IP.

---



## 3. Scope address configuration

The module looks for the scope address in this order:

1. Address passed directly to `DHOController(...)` or the CLI `--address` option.
2. `SCOPE_ADDRESS` environment variable.
3. VISA scan fallback when possible.

Example `.env` file:

```env
SCOPE_ADDRESS=192.168.0.5
```

Example shell export:

```bash
export SCOPE_ADDRESS=192.168.0.5
```

For a raw TCP socket VISA resource, the helper uses:

```text
TCPIP0::<address>::5555::SOCKET
```

For an instrument resource, it can also try:

```text
TCPIP0::<address>::INSTR
```

---

## 4. Basic command-line usage

Make the script executable:

```bash
chmod +x dho_tools.py
```

Scan VISA resources:

```bash
./dho_tools.py scan
```

Scan and only show DHO-like instruments:

```bash
./dho_tools.py scan --only-dho
```

Print identity:

```bash
./dho_tools.py id --address 192.168.0.5
```

Print identity and channel state:

```bash
./dho_tools.py status --address 192.168.0.5
```

Enable channels:

```bash
./dho_tools.py enable 1 2 --address 192.168.0.5
```

Disable channels:

```bash
./dho_tools.py disable 3 4 --address 192.168.0.5
```

Distribute currently active channels vertically, preview only:

```bash
./dho_tools.py layout --address 192.168.0.5
```

Distribute currently active channels vertically and apply the offsets:

```bash
./dho_tools.py layout --address 192.168.0.5 --apply
```

Distribute selected channels and use measured peak-to-peak voltage to warn about clipping:

```bash
./dho_tools.py layout --address 192.168.0.5 --channels 1 2 3 --measure-vpp --apply
```

Measure active channels:

```bash
./dho_tools.py measure --address 192.168.0.5 --item VPP
```

Measure selected channels:

```bash
./dho_tools.py measure --address 192.168.0.5 --channels 1 2 --item FREQUENCY
```

Run, stop, single acquisition, and force trigger:

```bash
./dho_tools.py run --address 192.168.0.5
./dho_tools.py stop --address 192.168.0.5
./dho_tools.py single --address 192.168.0.5
./dho_tools.py force --address 192.168.0.5
```

---

## 5. Transport modes

The module supports three transport modes:

| Mode     | Meaning                                                                  | When to use                                                      |
| -------- | ------------------------------------------------------------------------ | ---------------------------------------------------------------- |
| `auto`   | Prefer `pydho800` when an IP address is available, otherwise use PyVISA. | Default. Best for normal use.                                    |
| `pydho`  | Force the `pydho800` transport.                                          | Use when you want waveform capture through `query_waveform()`.   |
| `pyvisa` | Force direct PyVISA control.                                             | Use for debugging raw VISA behavior or if `pydho800` misbehaves. |

CLI example:

```bash
./dho_tools.py status --address 192.168.0.5 --transport pyvisa
```

Python example:

```python
from rich.console import Console

from dho_tools import DHOController

console = Console()

with DHOController(address="192.168.0.5", transport="pyvisa") as scope:
    console.print(scope.idn())
```

---

## 6. Channel model

The module uses a `Channel` enum:

```python
from dho_tools import Channel

Channel.CH1
Channel.CH2
Channel.CH3
Channel.CH4
```

User-facing code uses normal oscilloscope numbering:

```python
scope.set_channel_enabled(Channel.CH1, True)
scope.set_channel_scale(1, 0.1)
scope.set_channel_offset("CH2", 0.0)
```

Internally, `pydho800` uses zero-based channel numbers. The module hides that detail.

| User channel | SCPI source | `pydho800` index | Rich style    |
| ------------ | ----------- | ---------------: | ------------- |
| `CH1`        | `CHANnel1`  |              `0` | `yellow`      |
| `CH2`        | `CHANnel2`  |              `1` | `bright_cyan` |
| `CH3`        | `CHANnel3`  |              `2` | `magenta`     |
| `CH4`        | `CHANnel4`  |              `3` | `blue`        |

Channel labels can be rendered as styled Rich text:

```python
from rich.console import Console
from dho_tools import Channel

console = Console()
console.print(Channel.CH1.text())
console.print(f"Measuring {Channel.CH2.markup()}")
```

---

## 7. Minimal Python examples

### 7.1 Print identity and channel table

```python
from dho_tools import DHOController

with DHOController.from_env() as scope:
    scope.print_identity()
    scope.print_channel_table()
```

### 7.2 Enable two channels and set scales

```python
from dho_tools import DHOController, Channel

with DHOController.from_env() as scope:
    scope.enable_channels(Channel.CH1, Channel.CH2)
    scope.set_channel_scale(Channel.CH1, 0.1)   # 100 mV/div
    scope.set_channel_scale(Channel.CH2, 0.5)   # 500 mV/div
    scope.set_channel_offset(Channel.CH1, 0.0)
    scope.set_channel_offset(Channel.CH2, 0.0)
    scope.print_channel_table()
```

### 7.3 Measure voltage peak-to-peak

```python
from rich.console import Console
from rich.table import Table

from dho_tools import DHOController, MeasurementItem, format_si

console = Console()

with DHOController.from_env() as scope:
    values = scope.measure_many(item=MeasurementItem.VPP)

    table = Table(title="VPP measurements")
    table.add_column("Channel")
    table.add_column("VPP")

    for channel, value in values.items():
        table.add_row(channel.text(), format_si(value, "V"))

    console.print(table)
```

### 7.4 Measure frequency on selected channels

```python
from rich.console import Console
from rich.table import Table

from dho_tools import DHOController, Channel, MeasurementItem, format_si

console = Console()

with DHOController.from_env() as scope:
    table = Table(title="Frequency")
    table.add_column("Channel")
    table.add_column("Frequency")

    for channel in (Channel.CH1, Channel.CH2):
        frequency = scope.measure(channel, MeasurementItem.FREQUENCY)
        table.add_row(channel.text(), format_si(frequency, "Hz"))

    console.print(table)
```

### 7.5 Use direct SCPI when no wrapper exists yet

```python
from rich.console import Console

from dho_tools import DHOController

console = Console()

with DHOController.from_env() as scope:
    scope.write(":SYSTem:BEEPer OFF")
    beeper_state = scope.query(":SYSTem:BEEPer?")
    console.print(f"Beeper state: {beeper_state}")
```

This is one of the main reasons the module exists: you can use the higher-level helpers for common actions and still drop directly to SCPI without restructuring your script.

---

## 8. Vertical channel distribution

The method:

```python
scope.distribute_active_channels(...)
```

tries to place active channels evenly across the vertical graticule by calculating a target offset for each channel.

The rough idea is:

```text
offset = target_div_from_center * scale_v_per_div - center_voltage
```

For example, if `CH1` is assigned `+3 div` and its scale is `100 mV/div`, then its desired vertical offset is approximately:

```text
offset = +3 * 0.1 V = +0.3 V
```

The function does **not** blindly trust the calculation. It checks the DHO offset limit for the current vertical scale and emits warnings when the calculated offset is outside what the scope can apply.

### Preview layout without applying

```python
from dho_tools import DHOController

with DHOController.from_env() as scope:
    scope.distribute_active_channels(apply=False)
```

### Apply layout

```python
from dho_tools import DHOController

with DHOController.from_env() as scope:
    scope.distribute_active_channels(apply=True)
```

### Use measured VPP to warn about clipping

```python
from dho_tools import DHOController

with DHOController.from_env() as scope:
    scope.distribute_active_channels(
        apply=True,
        measure_vpp=True,
        edge_margin_div=0.75,
        guard_div=0.25,
    )
```

### Use expected VPP values instead of measuring

```python
from dho_tools import DHOController, Channel

with DHOController.from_env() as scope:
    scope.distribute_active_channels(
        channels=[Channel.CH1, Channel.CH2],
        apply=True,
        expected_vpp={
            Channel.CH1: 1.0,
            Channel.CH2: 3.3,
        },
    )
```

### Important limitation

Vertical distribution only moves the trace reference positions. It does not magically make a huge signal fit. If the signal amplitude is too large relative to the selected `V/div`, it can still clip. Use one of these before layout:

```python
scope.auto_scale_active_by_vpp()
```

or manually set scales:

```python
scope.set_channel_scale(1, 0.5)
scope.set_channel_scale(2, 1.0)
```

---

## 9. Auto-scaling by measured VPP

Auto-scaling uses the scope's measurement engine to estimate peak-to-peak voltage, then chooses a 1-2-5 style vertical scale.

Auto-scale one channel:

```python
from rich.console import Console

from dho_tools import DHOController, Channel, format_si

console = Console()

with DHOController.from_env() as scope:
    scale = scope.auto_scale_channel_by_vpp(Channel.CH1, target_divisions=5.5)
    console.print(f"Applied scale: {format_si(scale, 'V/div')}")
```

Auto-scale active channels:

```python
from rich.console import Console
from rich.table import Table

from dho_tools import DHOController, format_si

console = Console()

with DHOController.from_env() as scope:
    applied = scope.auto_scale_active_by_vpp(target_divisions=5.5)

    table = Table(title="Auto-scale results")
    table.add_column("Channel")
    table.add_column("Scale")

    for channel, scale in applied.items():
        table.add_row(channel.text(), format_si(scale, "V/div"))

    console.print(table)
```

This depends on the signal being stable enough for the scope's measurement engine to return a sane value.

---

## 10. Waveform capture

Waveform capture is intentionally routed through `pydho800`:

```python
scope.query_waveform(...)
```

This requires:

```python
transport="pydho"
```

or default `transport="auto"` with an IP address available.

Example:

```python
from rich.console import Console

from dho_tools import DHOController, Channel

console = Console()

with DHOController.from_env(transport="pydho") as scope:
    data = scope.query_waveform([Channel.CH1, Channel.CH2])

    console.print(data.keys())
    console.print(f"Samples: {len(data['x'])}")
```

The module normalizes waveform keys:

```text
x
ch1
ch2
ch3
ch4
```

So instead of remembering whether `pydho800` returned `y`, `y0`, or `y1`, your script can use stable channel names.

Example with plotting:

```python
from rich.console import Console
import matplotlib.pyplot as plt

from dho_tools import DHOController, Channel

console = Console()

with DHOController.from_env(transport="pydho") as scope:
    data = scope.query_waveform([Channel.CH1, Channel.CH2])

console.print(f"Captured {len(data['x'])} points")

plt.plot(data["x"], data["ch1"], label="CH1")
plt.plot(data["x"], data["ch2"], label="CH2")
plt.legend()
plt.show()
```

---

## 11. Main public API

### 11.1 Controller construction

```python
DHOController(
    address=None,
    visa_resource=None,
    transport="auto",
    timeout_ms=5000,
    port=5555,
)
```

Common forms:

```python
DHOController(address="192.168.0.5")
DHOController(visa_resource="TCPIP0::192.168.0.5::5555::SOCKET")
DHOController.from_env()
```

Use as a context manager:

```python
with DHOController.from_env() as scope:
    scope.print_identity()
```

Manual connection is also available:

```python
scope = DHOController.from_env()
scope.connect()
try:
    scope.print_identity()
finally:
    scope.close()
```

Context manager usage is cleaner and harder to mess up.

---

### 11.2 Raw SCPI

| Method                       | Purpose                                        |
| ---------------------------- | ---------------------------------------------- |
| `write(command)`             | Send a SCPI command.                           |
| `query(command)`             | Send a SCPI query and return stripped text.    |
| `query_float(command)`       | Query and parse as `float`.                    |
| `query_bool(command)`        | Query and parse as `bool`.                     |
| `opc_wait()`                 | Query `*OPC?` and wait for operation complete. |
| `read_errors(max_errors=16)` | Read and clear the scope error queue.          |

Examples:

```python
scope.write(":CHANnel1:DISPlay ON")
scale = scope.query_float(":CHANnel1:SCALe?")
errors = scope.read_errors()
```

---

### 11.3 Identity and acquisition control

| Method             | Purpose                            |
| ------------------ | ---------------------------------- |
| `idn()`            | Return raw `*IDN?` response.       |
| `identify()`       | Return parsed identity dictionary. |
| `print_identity()` | Print identity table using Rich.   |
| `run()`            | Start acquisition.                 |
| `stop()`           | Stop acquisition.                  |
| `single()`         | Single acquisition.                |
| `force_trigger()`  | Force trigger.                     |

Example:

```python
scope.stop()
scope.single()
scope.force_trigger()
```

---

### 11.4 Channel enable/disable

| Method                                  | Purpose                               |
| --------------------------------------- | ------------------------------------- |
| `channel_enabled(channel)`              | Query whether a channel is displayed. |
| `set_channel_enabled(channel, enabled)` | Enable/disable one channel.           |
| `enable_channels(*channels)`            | Enable several channels.              |
| `disable_channels(*channels)`           | Disable several channels.             |
| `active_channels()`                     | Return active/displayed channels.     |
| `set_all_channels_enabled(enabled)`     | Enable/disable all channels.          |

Examples:

```python
scope.set_channel_enabled(1, True)
scope.enable_channels(1, 2, 3)
scope.disable_channels("CH4")
active = scope.active_channels()
```

---

### 11.5 Channel scale, offset, probe, coupling, labels

| Method                                         | Purpose                             |
| ---------------------------------------------- | ----------------------------------- |
| `get_channel_scale(channel)`                   | Query vertical scale in V/div.      |
| `set_channel_scale(channel, scale_v_per_div)`  | Set vertical scale.                 |
| `get_channel_offset(channel)`                  | Query vertical offset in V.         |
| `set_channel_offset(channel, offset_v)`        | Set vertical offset.                |
| `get_channel_position(channel)`                | Query vertical position.            |
| `set_channel_position(channel, position_v)`    | Set vertical position.              |
| `get_channel_probe(channel)`                   | Query probe ratio.                  |
| `set_channel_probe(channel, ratio)`            | Set probe ratio.                    |
| `get_channel_coupling(channel)`                | Query coupling.                     |
| `set_channel_coupling(channel, coupling)`      | Set coupling: `DC`, `AC`, or `GND`. |
| `get_channel_bandwidth_limit(channel)`         | Query bandwidth limit.              |
| `set_channel_bandwidth_limit(channel, limit)`  | Set bandwidth limit.                |
| `get_channel_units(channel)`                   | Query channel units.                |
| `set_channel_units(channel, unit)`             | Set channel units.                  |
| `get_channel_invert(channel)`                  | Query inversion.                    |
| `set_channel_invert(channel, enabled)`         | Enable/disable inversion.           |
| `set_channel_label(channel, label, show=True)` | Set channel label.                  |
| `get_channel_label(channel)`                   | Query channel label.                |

Example:

```python
from dho_tools import Coupling, BandwidthLimit

scope.set_channel_probe(1, 10)
scope.set_channel_coupling(1, Coupling.DC)
scope.set_channel_bandwidth_limit(1, BandwidthLimit.BW20M)
scope.set_channel_scale(1, 0.1)
scope.set_channel_offset(1, 0.0)
scope.set_channel_label(1, "DDS OUT")
```

---

### 11.6 Timebase and memory depth

| Method                                | Purpose                                |
| ------------------------------------- | -------------------------------------- |
| `get_timebase_scale()`                | Query horizontal scale in seconds/div. |
| `set_timebase_scale(seconds_per_div)` | Set horizontal scale.                  |
| `get_memory_depth()`                  | Query memory depth.                    |
| `set_memory_depth(depth)`             | Set memory depth string.               |

Example:

```python
scope.set_timebase_scale(100e-6)  # 100 µs/div
scope.set_memory_depth("10M")
```

Memory depth matters for waveform capture. More memory means more samples but slower transfers.

---

### 11.7 Measurements

| Method                                                        | Purpose                                           |
| ------------------------------------------------------------- | ------------------------------------------------- |
| `measure(channel, item=MeasurementItem.VPP)`                  | Query one measurement item from one channel.      |
| `measure_many(channels=None, item=MeasurementItem.VPP)`       | Query the same measurement from several channels. |
| `print_measurements(channels=None, item=MeasurementItem.VPP)` | Print a Rich measurement table.                   |

Supported `MeasurementItem` enum values:

| Enum        | Meaning                   |
| ----------- | ------------------------- |
| `VPP`       | Peak-to-peak voltage.     |
| `VMAX`      | Maximum voltage.          |
| `VMIN`      | Minimum voltage.          |
| `VTOP`      | Top voltage.              |
| `VBASE`     | Base voltage.             |
| `VAMP`      | Amplitude.                |
| `VAVG`      | Average voltage.          |
| `VRMS`      | Root mean square voltage. |
| `FREQUENCY` | Frequency.                |
| `PERIOD`    | Period.                   |
| `RISE_TIME` | Rise time.                |
| `FALL_TIME` | Fall time.                |
| `POS_WIDTH` | Positive pulse width.     |
| `NEG_WIDTH` | Negative pulse width.     |
| `POS_DUTY`  | Positive duty cycle.      |
| `NEG_DUTY`  | Negative duty cycle.      |
| `OVERSHOOT` | Overshoot.                |
| `PRESHOOT`  | Preshoot.                 |

Example:

```python
from dho_tools import MeasurementItem

vpp = scope.measure(1, MeasurementItem.VPP)
freq = scope.measure(1, MeasurementItem.FREQUENCY)
rms = scope.measure(1, MeasurementItem.VRMS)
```

---

### 11.8 State snapshots and tables

| Method                            | Purpose                                 |
| --------------------------------- | --------------------------------------- |
| `snapshot_channel_state(channel)` | Return a `ChannelState` dataclass.      |
| `snapshot_all_channels()`         | Return a list of all channel states.    |
| `print_channel_table()`           | Print a Rich table of channel settings. |

Example:

```python
state = scope.snapshot_channel_state(1)
print(state.scale_v_per_div)
print(state.offset_v)
```

The state dataclass includes:

```text
channel
enabled
scale_v_per_div
offset_v
position_v
probe_ratio
coupling
bandwidth_limit
unit
inverted
label
```

---

## 12. Utility functions

### `format_si(value, unit="")`

Formats a number with SI prefixes:

```python
from rich.console import Console
from dho_tools import format_si

console = Console()
console.print(format_si(0.0012, "V"))   # 1.2 mV
console.print(format_si(1_000_000, "Hz"))  # 1 MHz
```

### `nice_125_ceil(value)`

Returns the next 1-2-5 decade value greater than or equal to `value`:

```python
nice_125_ceil(0.0031)  # 0.005
nice_125_ceil(0.011)   # 0.02
nice_125_ceil(0.26)    # 0.5
```

Used by the auto-scaling helper.

### `offset_limit_for_scale(scale_v_per_div)`

Returns the DHO offset limit for the current vertical scale.

Example:

```python
from rich.console import Console
from dho_tools import offset_limit_for_scale, format_si

console = Console()
limit = offset_limit_for_scale(0.1)
console.print(format_si(limit, "V"))
```

---

## 13. Enums

### `Channel`

```python
Channel.CH1
Channel.CH2
Channel.CH3
Channel.CH4
```

### `TransportMode`

```python
TransportMode.AUTO
TransportMode.PYDHO
TransportMode.PYVISA
```

### `Coupling`

```python
Coupling.DC
Coupling.AC
Coupling.GND
```

### `BandwidthLimit`

```python
BandwidthLimit.OFF
BandwidthLimit.BW20M
```

### `ChannelUnit`

```python
ChannelUnit.VOLTAGE
ChannelUnit.AMPERE
ChannelUnit.WATT
ChannelUnit.UNKNOWN
```

### `MeasurementItem`

Measurement enum values map to SCPI measurement item names.

Example:

```python
scope.measure(1, MeasurementItem.VPP)
```

---

## 14. Recommended scripting patterns

### 14.1 Quick measurement script

```python
#!/usr/bin/env python3

from rich.console import Console
from rich.table import Table

from dho_tools import DHOController, MeasurementItem, format_si

console = Console()

with DHOController.from_env() as scope:
    channels = scope.active_channels()
    values = scope.measure_many(channels, item=MeasurementItem.VPP)

    table = Table(title="Active channel VPP")
    table.add_column("Channel")
    table.add_column("VPP")

    for channel, value in values.items():
        table.add_row(channel.text(), format_si(value, "V"))

    console.print(table)
```

### 14.2 Setup script for a two-channel measurement

```python
#!/usr/bin/env python3

from dho_tools import DHOController, Channel, Coupling

with DHOController.from_env() as scope:
    scope.disable_channels(3, 4)
    scope.enable_channels(1, 2)

    for channel in (Channel.CH1, Channel.CH2):
        scope.set_channel_probe(channel, 10)
        scope.set_channel_coupling(channel, Coupling.DC)
        scope.set_channel_offset(channel, 0.0)

    scope.set_channel_scale(1, 0.5)
    scope.set_channel_scale(2, 0.5)
    scope.set_timebase_scale(100e-6)
    scope.distribute_active_channels(apply=True)
    scope.print_channel_table()
```

### 14.3 Capture waveform and save raw data later

```python
#!/usr/bin/env python3

from rich.console import Console

from dho_tools import DHOController, Channel

console = Console()

with DHOController.from_env(transport="pydho") as scope:
    scope.stop()
    data = scope.query_waveform([Channel.CH1, Channel.CH2])

console.print(f"Captured {len(data['x'])} samples")
console.print(data.keys())
```

This is intentionally minimal. For a real data logger, add CSV/JSON export around the returned `data` dictionary.

---

## 15. Troubleshooting

### 15.1 `pyvisa` cannot find the instrument

Run:

```bash
./dho_tools.py scan
```

If the scope does not appear, try direct IP mode:

```bash
./dho_tools.py status --address 192.168.0.5 --transport pyvisa
```

Also verify basic network reachability:

```bash
ping 192.168.0.5
```

### 15.2 VISA timeout

Likely causes:

* Wrong resource type.
* Wrong termination settings.
* Scope busy or not responding.
* Bad IP address.
* TCP socket already held by another process.

The module sets read/write termination to line feed for PyVISA resources when possible.

### 15.3 `query_waveform()` fails

`query_waveform()` requires the `pydho800` transport.

Use:

```python
with DHOController.from_env(transport="pydho") as scope:
    data = scope.query_waveform([1, 2])
```

or CLI-independent Python:

```python
scope = DHOController(address="192.168.0.5", transport="pydho")
```

### 15.4 Measurement returns `nan`

The scope sometimes returns extremely large sentinel-like values when a measurement is invalid. The module converts those to `math.nan`.

Common reasons:

* Signal is not periodic enough for the selected measurement.
* Channel is off.
* Signal is clipped.
* Trigger/timebase is not appropriate.
* Measurement item does not apply to the waveform.

### 15.5 Layout warns about offset limit

That means the calculated offset is outside what the scope allows for the current vertical scale.

Fixes:

* Increase the vertical scale.
* Reduce the number of channels being distributed.
* Use smaller target margins.
* Accept that the desired layout is not physically possible with those settings.

### 15.6 Layout warns about clipping

That means the waveform amplitude probably does not fit around the planned trace position.

Fixes:

```python
scope.auto_scale_active_by_vpp()
scope.distribute_active_channels(apply=True, measure_vpp=True)
```

or manually choose larger `V/div` values.

---

## 16. Editing the module

Open it with Vim:

```bash
vim dho_tools.py
```

Useful areas to extend:

| Area               | What to add                                                        |
| ------------------ | ------------------------------------------------------------------ |
| `MeasurementItem`  | Add missing DHO measurement item names.                            |
| Channel helpers    | Add commands like skew, fine scale, deskew, or offset calibration. |
| Trigger helpers    | Add edge, pulse, slope, runt, SPI, UART, or I²C trigger setup.     |
| Waveform export    | Add CSV, JSON, NumPy, or SQLite output.                            |
| Screenshot support | Add display capture from SCPI if needed.                           |
| Decode helpers     | Add protocol decode setup commands.                                |

The intended extension style is simple: wrap the SCPI command in a small method, then add a Rich print helper only if the output is something you actually read in the terminal.

---

## 17. Practical philosophy

Use this module in layers:

1. **CLI** when you just want to inspect, enable, measure, or layout channels.
2. **High-level methods** when writing quick automation scripts.
3. **Raw SCPI** when testing a command from the programming guide.
4. **New wrapper methods** once a raw SCPI command becomes something you use often.

Do not over-abstract too early. The oscilloscope already speaks a clean command language. The useful abstraction is not hiding SCPI completely; it is making repetitive tasks frictionless while keeping SCPI visible enough that the script remains educational.

