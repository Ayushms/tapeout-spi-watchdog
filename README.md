![](../../workflows/gds/badge.svg) ![](../../workflows/docs/badge.svg) ![](../../workflows/test/badge.svg)

# Hardware SPI Bus Anomaly & Watchdog Monitor

A small [Tiny Tapeout](https://tinytapeout.com) ASIC for the SKY130 process (TTSKY26e shuttle). It listens passively
to an SPI bus, decodes the bytes on MOSI, flags bus anomalies, and runs a watchdog that bites if the SPI master stops
sending valid transactions.

- **Monitors:** SCLK, MOSI, CS_N (SPI mode 0 / 3, MSB first), read-only
- **Anomalies:** partial-byte frames, CS_N stuck low, SCLK while CS_N is high, SCLK glitches, watchdog expiry
- **Watchdog:** kicked by every complete, error-free transaction; window 1.64 ms to 105 ms
- **Clock:** 10 MHz, SCLK up to 2.5 MHz (1 MHz recommended)
- **Size:** 1x1 tile
- **Layout viewer:** https://ayushms.github.io/tapeout-spi-watchdog/
- **Datasheet:** [docs/info.md](docs/info.md)

## How it works

| Block | Description |
|---|---|
| Input synchronizers | 2-flop synchronizers on SCLK, MOSI, CS_N and CLR, with edge detection on SCLK and CS_N |
| SPI byte decoder | 3-bit bit counter and shift register; each 8th rising SCLK edge stores the byte in `last_byte` |
| Frame checker | flags CS_N rising when the bit counter is not 0 (partial byte) |
| Spurious clock detector | flags any SCLK edge while CS_N is high |
| Glitch detector | 2-bit SCLK phase counter; flags an SCLK phase shorter than 2 system clocks inside a transaction |
| CS timeout | 19-bit counter of how long CS_N has been low, compared with the TSEL limit |
| Watchdog | 21-bit counter reset by each valid transaction; WARN at half the window, BITE at the full window |
| Anomaly counter | 8-bit saturating count of all anomaly events, readable on `uio` with VIEW=1 |

All anomaly flags are sticky until CLR. A transaction kicks the watchdog only if it ends on a byte boundary, carried
at least one byte, and had no glitch or CS timeout. The source is in [src/project.v](src/project.v).

## Pinout

| Pin | Direction | Function |
|---|---|---|
| `ui[0]` | in | SCLK (monitored) |
| `ui[1]` | in | MOSI (monitored) |
| `ui[2]` | in | CS_N (monitored, active low) |
| `ui[3]` | in | VIEW: 0 = last byte on `uio`, 1 = anomaly counter on `uio` |
| `ui[5:4]` | in | TSEL: watchdog and CS timeout select |
| `ui[6]` | in | CLR: high clears all flags, the counter and the watchdog |
| `ui[7]` | in | WDT_EN: enables the watchdog |
| `uo[0]` | out | ALERT, OR of all sticky flags |
| `uo[1]` | out | WDT_BITE (sticky) |
| `uo[2]` | out | FRAME_ERR (sticky) |
| `uo[3]` | out | CS_TIMEOUT (sticky) |
| `uo[4]` | out | SPURIOUS_CLK (sticky) |
| `uo[5]` | out | GLITCH (sticky) |
| `uo[6]` | out | BUS_ACTIVE, CS_N is low |
| `uo[7]` | out | WDT_WARN, half the watchdog window has passed |
| `uio[7:0]` | out | DATA: last received byte or anomaly counter |

| TSEL | Watchdog window | CS_N low timeout |
|---|---|---|
| 00 | 2^14 clocks, 1.64 ms | 2^12 clocks, 0.41 ms |
| 01 | 2^16 clocks, 6.55 ms | 2^14 clocks, 1.64 ms |
| 10 | 2^18 clocks, 26.2 ms | 2^16 clocks, 6.55 ms |
| 11 | 2^20 clocks, 104.9 ms | 2^18 clocks, 26.2 ms |

## Testing

### Simulation

The cocotb testbench in [test/](test) bit-bangs an SPI master and checks 15 cases: byte capture in mode 0 and mode 3,
multi-byte transactions, each anomaly flag, the anomaly counter, CLR, the watchdog with and without kicks, invalid
transactions not counting as kicks, and the timeout select.

```sh
cd test
make -B              # Linux / macOS
python run_local.py  # Windows, no make needed
```

The GitHub Actions workflows run the same tests on the RTL and on the gate-level netlist after hardening.

### Simulation waveforms

A mode 0 transaction carrying 0xA5 (MSB first). The byte appears on `uio_out` after the 8th rising SCLK edge.

![SPI byte 0xA5](docs/images/01_spi_byte_0xA5.png)

A three-byte transaction (0x12, 0x34, 0x56). `uio_out` updates after each byte.

![Multi-byte transaction](docs/images/02_multibyte_transaction.png)

Mode 3, where SCLK idles high. Bytes decode correctly and no spurious clock is reported.

![Mode 3](docs/images/03_mode3_bytes.png)

CS_N rises after only 5 bits, so FRAME_ERR and ALERT are set. CLR clears them.

![Frame error](docs/images/04_frame_error.png)

SCLK toggles while CS_N is high: SPURIOUS_CLK is set and no data is shifted in.

![Spurious clock](docs/images/05_spurious_clock.png)

A 100 ns SCLK pulse inside a transaction. The synchronized SCLK has a 1-clock phase, which sets GLITCH.

![SCLK glitch](docs/images/06_sclk_glitch.png)

CS_N held low for more than 2^12 clocks (TSEL=00) sets CS_TIMEOUT.

![CS timeout](docs/images/07_cs_timeout.png)

With VIEW=1, `uio_out` shows the anomaly counter. Three partial frames count 1, 2, 3, the clean byte does not count,
and CLR resets it.

![Anomaly counter](docs/images/08_anomaly_counter.png)

A transaction every ~0.93 ms keeps the watchdog counter below the 2^14 limit. WARN goes high in the second half of
each window and a kick clears it.

![Watchdog kicked](docs/images/09_watchdog_kicked.png)

When kicks stop, WDT_BITE is set after 2^14 clocks. A later kick does not clear it, CLR does and restarts the window.

![Watchdog bite](docs/images/10_watchdog_bite.png)

After reset all flags are low and all `uio` pins are outputs.

![Reset and idle](docs/images/11_reset_and_idle.png)

### On the chip

1. On the Tiny Tapeout demo board, select this project, set the clock to 10 MHz and reset it.
2. Set `ui[5:4]` (TSEL) to `00`, `ui[3]` (VIEW) low, `ui[7]` (WDT_EN) low.
3. Wire the SPI master (for example the RP2040 or an Arduino through a level shifter) to `ui[0]` SCLK, `ui[1]` MOSI
   and `ui[2]` CS_N. Use SPI mode 0 or 3 at 1 MHz or slower.
4. Send bytes and read them back on `uio[7:0]`.
5. Make anomalies (stop a transfer mid-byte, hold CS_N low, toggle SCLK with CS_N high) and watch `uo[5:0]`.
6. Pulse `ui[6]` (CLR) to clear the flags.
7. Set WDT_EN high and send a byte at least every 1.6 ms. Stop sending and WDT_BITE (`uo[1]`) goes high.

Things to watch on real hardware:

- **SCLK speed.** Each SCLK phase must be at least 2 system clocks (200 ns at 10 MHz). Faster clocks are reported as
  glitches.
- **CS_N to SCLK spacing.** Keep at least 200 ns between a CS_N edge and the nearest SCLK edge, or the SCLK edge may be
  reported as spurious.
- **Configuration pins.** VIEW, TSEL and WDT_EN are not synchronized. Change them while the bus is idle.
- **Voltage.** The chip is a 3.3 V part. Never drive its pins from 5 V without a level shifter.

See the [datasheet](docs/info.md) for details.

## Open-source flow

| Step | Tool |
|---|---|
| Simulation | Icarus Verilog + cocotb |
| Synthesis | Yosys + ABC |
| Floorplan, place, CTS, route | OpenROAD (via LibreLane) |
| Static timing | OpenSTA |
| DRC / LVS | Magic / Netgen |
| PDK | SkyWater SKY130 |

Licensed under [Apache 2.0](LICENSE).
