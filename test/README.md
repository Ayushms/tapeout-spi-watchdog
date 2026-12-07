# Testbench for the SPI bus anomaly & watchdog monitor

This testbench uses [cocotb](https://docs.cocotb.org/en/stable/) to drive `tt_um_ayushms_spi_watchdog` through
[tb.v](tb.v). [test.py](test.py) contains a bit-banged SPI master (mode 0 and mode 3, MSB first, 1 MHz SCLK by
default) and checks:

| Test | What it checks |
|---|---|
| `test_reset_idle` | All flags low after reset, all `uio` pins are outputs, nothing happens on an idle bus |
| `test_bytes_captured` | 0xA5, 0x3C, 0x00, 0xFF, 0x81 and a 3-byte transaction appear on `uio_out`, no flags |
| `test_mode3_bytes` | Mode 3 (SCLK idles high) decodes correctly with no spurious-clock flag |
| `test_bus_active` | BUS_ACTIVE follows CS_N; an empty CS_N pulse is not an anomaly |
| `test_frame_error` | 5 bits and 12 bits set FRAME_ERR; CLR clears it; the complete first byte is still captured |
| `test_spurious_clock` | SCLK toggling with CS_N high sets SPURIOUS_CLK and shifts no data |
| `test_glitch` | A 1-clock SCLK pulse sets GLITCH; a 2.5 MHz SCLK (2-clock phases) is accepted |
| `test_cs_timeout` | CS_N held low past 2^12 clocks sets CS_TIMEOUT once; the flag is sticky |
| `test_anomaly_counter` | VIEW=1 shows the event count; clean bytes do not count; CLR resets it |
| `test_watchdog_kicked` | Clean transactions every ~0.93 ms prevent a bite; WARN rises at half window and a kick clears it |
| `test_watchdog_bite` | No kick for 2^14 clocks sets WDT_BITE; a kick does not clear it; CLR restarts the window |
| `test_bad_transactions_do_not_kick` | Partial-byte transactions do not kick the watchdog |
| `test_empty_cs_does_not_kick` | CS_N pulses without data do not kick the watchdog |
| `test_watchdog_disabled` | With WDT_EN low there is no bite or warning |
| `test_timeout_select` | TSEL=01 stretches the watchdog window to 2^16 clocks |

The clock is 10 MHz (100 ns period). The whole run simulates about 23 ms and takes around 20 s.

## Setting up

```sh
pip install -r requirements.txt
```

You also need [Icarus Verilog](https://steveicarus.github.io/iverilog/) on your PATH.

## How to run

To run the RTL simulation on Linux or macOS:

```sh
make -B
```

On Windows, or anywhere without `make`, use the cocotb Python runner instead:

```sh
python run_local.py
```

Both print `TESTS=15 PASS=15 FAIL=0` when everything passes.

## Gate-level simulation

The `gl_test` job in the gds GitHub workflow runs these same tests on the hardened netlist after every push. The tests
only use the top-level pins, so they work on the netlist unchanged.

To run it locally, you need the SKY130 PDK (set `PDK_ROOT`). Copy the gate-level netlist produced by hardening to
`gate_level_netlist.v` in this folder, then run:

```sh
make -B GATES=yes
```

## How to view the waveform file

Each run writes `tb.fst` in this folder. Add `ui_in`, `uo_out` and `uio_out` to see the bus and the flags. In the RTL
simulation you can also add internal signals such as `bit_cnt`, `cs_cnt` and `wdt_cnt` from `tb.user_project`.

Using GTKWave:

```sh
gtkwave tb.fst tb.gtkw
```

Using Surfer:

```sh
surfer tb.fst
```

You can also drag `tb.fst` onto [app.surfer-project.org](https://app.surfer-project.org) in a browser.

To save VCD instead of FST, edit tb.v to use `$dumpfile("tb.vcd");` and run `make -B FST=`.
