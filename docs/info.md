<!---

This file is used to generate your project datasheet. Please fill in the information below and delete any unused
sections.

You can also include images in this folder and reference them in the markdown. Each image must be less than
512 kb in size, and the combined size of all images must be less than 1 MB.
-->

## How it works

This chip is a passive hardware monitor for an SPI bus. It only listens to SCLK, MOSI and CS_N (it never drives the
bus), decodes the bytes on MOSI, and raises a flag when the bus does something wrong. A watchdog timer checks that
the bus master keeps talking: every complete, error-free SPI transaction "kicks" the watchdog, and if no kick arrives
within the selected window the watchdog bites.

- **Clock:** 10 MHz. SCLK, MOSI, CS_N and CLR pass through two-flop synchronizers.
- **SPI format:** mode 0 or mode 3 (data sampled on the rising SCLK edge), MSB first, 8-bit bytes, any number of
  bytes per transaction.
- **SCLK speed:** each SCLK high and low phase must last at least 2 system clocks, so SCLK can be up to 2.5 MHz.
  1 MHz or slower is recommended.

### Anomalies detected

All anomaly flags are sticky: they stay high until CLR (`ui[6]`) is pulsed high. `ALERT` (`uo[0]`) is the OR of all
of them.

| Flag | Pin | Set when |
|---|---|---|
| WDT_BITE | `uo[1]` | WDT_EN is high and no valid transaction (kick) arrived within the watchdog window |
| FRAME_ERR | `uo[2]` | CS_N rose with a partial byte (bit count not a multiple of 8) |
| CS_TIMEOUT | `uo[3]` | CS_N stayed low longer than the CS timeout |
| SPURIOUS_CLK | `uo[4]` | SCLK toggled while CS_N was high |
| GLITCH | `uo[5]` | an SCLK phase lasted less than 2 system clocks during a transaction |

A transaction counts as a watchdog kick only if CS_N rises on a byte boundary, at least one full byte was
transferred, and no glitch or CS timeout happened in it. An empty CS_N pulse is not a kick.

### Live status

| Signal | Pin | Meaning |
|---|---|---|
| BUS_ACTIVE | `uo[6]` | CS_N is low |
| WDT_WARN | `uo[7]` | more than half of the watchdog window has passed without a kick |
| DATA[7:0] | `uio[7:0]` | VIEW=0: the last complete byte on MOSI. VIEW=1: the 8-bit anomaly counter |

The anomaly counter counts every anomaly event (one per partial frame, timed-out transaction, spurious or glitched
SCLK edge, or bite) and saturates at 255. CLR resets it. All `uio` pins are outputs.

### Timeouts

`TSEL` (`ui[5:4]`) selects both timeouts:

| TSEL | Watchdog window | CS_N low timeout |
|---|---|---|
| 00 | 2^14 clocks, 1.64 ms | 2^12 clocks, 0.41 ms |
| 01 | 2^16 clocks, 6.55 ms | 2^14 clocks, 1.64 ms |
| 10 | 2^18 clocks, 26.2 ms | 2^16 clocks, 6.55 ms |
| 11 | 2^20 clocks, 104.9 ms | 2^18 clocks, 26.2 ms |

A clean SPI byte (0xA5) captured on `uio_out`:

![SPI byte 0xA5](images/01_spi_byte_0xA5.png)

The watchdog bites when the kicks stop, and CLR clears it:

![Watchdog bite](images/10_watchdog_bite.png)

## How to test

1. Set the project clock to 10 MHz and reset the design. All flags (`uo[5:0]`) are low.
2. Set `TSEL` (`ui[5:4]`) to `00`, `VIEW` (`ui[3]`) low and `WDT_EN` (`ui[7]`) low.
3. Connect the SPI bus of a microcontroller (for example the RP2040 on the demo board, or an Arduino through a level
   shifter) to `ui[0]` SCLK, `ui[1]` MOSI and `ui[2]` CS_N. Use SPI mode 0 or 3 at 1 MHz or slower.
4. Send a byte. It appears on `uio[7:0]` and no flag is set.
5. Make anomalies and watch the flags:
   - Raise CS_N after only a few bits (bit-bang it): FRAME_ERR.
   - Hold CS_N low for more than 0.41 ms: CS_TIMEOUT.
   - Toggle SCLK with CS_N high: SPURIOUS_CLK.
   - Pulse SCLK high for about one system clock (100 to 150 ns) while CS_N is low: GLITCH. A pulse shorter than
     100 ns can fall between two clock samples and be missed.
6. Pulse `CLR` (`ui[6]`) high to clear all flags.
7. Set `WDT_EN` high. Send a byte at least every 1.6 ms and WDT_BITE stays low. Stop sending and WDT_BITE goes high
   about 1.64 ms after the last transaction. WDT_WARN goes high halfway through the window.
8. Set `VIEW` high to read the anomaly counter on `uio[7:0]`.

### Timing notes

- Change MOSI on the falling SCLK edge (normal for modes 0 and 3) so it is stable at the rising edge.
- Keep at least 2 system clocks (200 ns) between a CS_N edge and the nearest SCLK edge. Otherwise the SCLK edge can be
  seen while CS_N is high and is reported as a spurious clock.
- `VIEW`, `TSEL` and `WDT_EN` are configuration pins and are not synchronized. Change them while the bus is idle.
- Changing `WDT_EN` to low resets the watchdog counter but does not clear a WDT_BITE that has already happened.

## External hardware

An SPI master to monitor, for example a microcontroller (RP2040, Arduino, ESP32) or an SPI peripheral bus on a
3.3 V board. Optionally LEDs on `uo[7:0]` to show the flags. Never drive the chip's pins from 5 V without a level
shifter.
