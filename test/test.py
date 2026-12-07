# SPDX-FileCopyrightText: © 2024 Tiny Tapeout
# SPDX-License-Identifier: Apache-2.0

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge

# ui_in bits
SCLK, MOSI, CS_N, VIEW, TSEL0, TSEL1, CLR, WDT_EN = range(8)
# uo_out bits
ALERT, WDT_BITE, FRAME_ERR, CS_TIMEOUT, SPURIOUS, GLITCH, BUS_ACTIVE, WDT_WARN = range(8)

HALF = 5  # SCLK half period in system clocks -> 1 MHz SCLK at 10 MHz

# Watchdog window and CS_N timeout for each TSEL value (must match src/project.v)
WDT_WINDOW = {0: 1 << 14, 1: 1 << 16, 2: 1 << 18, 3: 1 << 20}
CS_TIMEOUT_CLKS = {0: 1 << 12, 1: 1 << 14, 2: 1 << 16, 3: 1 << 18}


class Bus:
    """Holds the ui_in pin levels and drives them on the falling clock edge."""

    def __init__(self, dut):
        self.dut = dut
        self.ui = 1 << CS_N  # CS_N idle high, SCLK low (mode 0)

    def set(self, bit, value):
        if value:
            self.ui |= 1 << bit
        else:
            self.ui &= ~(1 << bit)
        self.dut.ui_in.value = self.ui

    def tsel(self, value):
        self.set(TSEL0, value & 1)
        self.set(TSEL1, (value >> 1) & 1)

    async def clocks(self, n):
        await ClockCycles(self.dut.clk, n)

    async def transfer(self, data, bits=None, mode=0, half=HALF):
        """Bit-bang one SPI transaction, MSB first, sampled on the rising SCLK edge."""
        idle = 1 if mode == 3 else 0
        self.set(SCLK, idle)
        await self.clocks(half)
        self.set(CS_N, 0)
        await self.clocks(half)
        total = len(data) * 8 if bits is None else bits
        stream = [(data[i // 8] >> (7 - i % 8)) & 1 for i in range(total)]
        for bit in stream:
            if mode == 3:
                self.set(SCLK, 0)
            self.set(MOSI, bit)
            await self.clocks(half)
            self.set(SCLK, 1)
            await self.clocks(half)
            if mode == 0:
                self.set(SCLK, 0)
        await self.clocks(half)
        self.set(CS_N, 1)
        self.set(MOSI, 0)
        await self.clocks(2 * half)

    async def clear(self):
        self.set(CLR, 1)
        await self.clocks(4)
        self.set(CLR, 0)
        await self.clocks(4)


def flag(dut, bit):
    return (int(dut.uo_out.value) >> bit) & 1


def flags(dut):
    return int(dut.uo_out.value) & 0x3F


async def start(dut, wdt_en=0, tsel=0):
    clock = Clock(dut.clk, 100, unit="ns")  # 10 MHz
    cocotb.start_soon(clock.start())
    bus = Bus(dut)
    dut.ena.value = 1
    dut.uio_in.value = 0
    bus.set(WDT_EN, wdt_en)
    bus.tsel(tsel)
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 10)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 5)
    await FallingEdge(dut.clk)
    return bus


@cocotb.test()
async def test_reset_idle(dut):
    bus = await start(dut)
    assert flags(dut) == 0, f"flags after reset: {flags(dut):06b}"
    assert flag(dut, BUS_ACTIVE) == 0 and flag(dut, WDT_WARN) == 0
    assert int(dut.uio_oe.value) == 0xFF, "all uio pins must be outputs"
    assert int(dut.uio_out.value) == 0x00
    await bus.clocks(1000)
    assert flags(dut) == 0


@cocotb.test()
async def test_bytes_captured(dut):
    bus = await start(dut)
    for value in [0xA5, 0x3C, 0x00, 0xFF, 0x81]:
        await bus.transfer([value])
        assert int(dut.uio_out.value) == value, f"sent 0x{value:02X} got 0x{int(dut.uio_out.value):02X}"
    # Multi-byte transaction: uio shows the last byte
    await bus.transfer([0x12, 0x34, 0x56])
    assert int(dut.uio_out.value) == 0x56
    assert flags(dut) == 0, f"clean traffic raised flags {flags(dut):06b}"


@cocotb.test()
async def test_mode3_bytes(dut):
    """Mode 3 (SCLK idles high) must decode correctly and not raise any flag."""
    bus = await start(dut)
    bus.set(SCLK, 1)
    await bus.clocks(10)
    await bus.clear()  # reset left SCLK low in the bus model before we raised it
    for value in [0xC3, 0x5A]:
        await bus.transfer([value], mode=3)
        assert int(dut.uio_out.value) == value
    assert flags(dut) == 0, f"mode 3 raised flags {flags(dut):06b}"


@cocotb.test()
async def test_bus_active(dut):
    bus = await start(dut)
    bus.set(CS_N, 0)
    await bus.clocks(4)
    assert flag(dut, BUS_ACTIVE) == 1
    bus.set(CS_N, 1)
    await bus.clocks(4)
    assert flag(dut, BUS_ACTIVE) == 0
    assert flags(dut) == 0  # an empty CS pulse is not an anomaly


@cocotb.test()
async def test_frame_error(dut):
    bus = await start(dut)
    await bus.transfer([0xF0], bits=5)
    assert flag(dut, FRAME_ERR) == 1 and flag(dut, ALERT) == 1
    assert flags(dut) == (1 << FRAME_ERR) | (1 << ALERT)
    await bus.clear()
    assert flags(dut) == 0
    # 12 bits = one full byte plus a partial one is still a frame error
    await bus.transfer([0xAB, 0xC0], bits=12)
    assert flag(dut, FRAME_ERR) == 1
    assert int(dut.uio_out.value) == 0xAB


@cocotb.test()
async def test_spurious_clock(dut):
    bus = await start(dut)
    for _ in range(3):
        bus.set(SCLK, 1)
        await bus.clocks(HALF)
        bus.set(SCLK, 0)
        await bus.clocks(HALF)
    assert flag(dut, SPURIOUS) == 1 and flag(dut, ALERT) == 1
    assert flag(dut, FRAME_ERR) == 0
    assert int(dut.uio_out.value) == 0x00, "clocks without CS must not shift data"


@cocotb.test()
async def test_glitch(dut):
    bus = await start(dut)
    bus.set(CS_N, 0)
    await bus.clocks(HALF)
    bus.set(SCLK, 1)  # one system-clock wide SCLK pulse
    await bus.clocks(1)
    bus.set(SCLK, 0)
    await bus.clocks(HALF)
    assert flag(dut, GLITCH) == 1 and flag(dut, ALERT) == 1
    bus.set(CS_N, 1)
    await bus.clocks(HALF)
    # A 2-clock phase (2.5 MHz SCLK) is the fastest accepted clock
    await bus.clear()
    await bus.transfer([0x69], half=2)
    assert int(dut.uio_out.value) == 0x69
    assert flags(dut) == 0, f"2.5 MHz SCLK raised flags {flags(dut):06b}"


@cocotb.test()
async def test_cs_timeout(dut):
    bus = await start(dut, tsel=0)
    bus.set(CS_N, 0)
    await bus.clocks(CS_TIMEOUT_CLKS[0] - 100)
    assert flag(dut, CS_TIMEOUT) == 0
    await bus.clocks(200)
    assert flag(dut, CS_TIMEOUT) == 1 and flag(dut, ALERT) == 1
    bus.set(CS_N, 1)
    await bus.clocks(10)
    assert flag(dut, CS_TIMEOUT) == 1, "flag must be sticky"
    # VIEW=1: counter shows exactly one anomaly for the whole long transaction
    bus.set(VIEW, 1)
    await bus.clocks(1)
    assert int(dut.uio_out.value) == 1


@cocotb.test()
async def test_anomaly_counter(dut):
    bus = await start(dut)
    bus.set(VIEW, 1)
    for i in range(1, 4):
        await bus.transfer([0xFF], bits=3)  # frame error
        assert int(dut.uio_out.value) == i
    await bus.transfer([0x42])  # clean byte does not count
    assert int(dut.uio_out.value) == 3
    bus.set(VIEW, 0)
    await bus.clocks(1)
    assert int(dut.uio_out.value) == 0x42
    bus.set(VIEW, 1)
    await bus.clear()
    assert int(dut.uio_out.value) == 0 and flags(dut) == 0


@cocotb.test()
async def test_watchdog_kicked(dut):
    """Regular clean transactions keep the watchdog from biting."""
    bus = await start(dut, wdt_en=1, tsel=0)
    window = WDT_WINDOW[0]
    for i in range(6):
        await bus.clocks(window // 2 + 1000)
        assert flag(dut, WDT_WARN) == 1, "WARN must be high after half the window"
        await bus.transfer([0x10 + i])
        assert flag(dut, WDT_WARN) == 0, "a kick must clear WARN"
        assert flag(dut, WDT_BITE) == 0
    assert flags(dut) == 0


@cocotb.test()
async def test_watchdog_bite(dut):
    bus = await start(dut, wdt_en=1, tsel=0)
    window = WDT_WINDOW[0]
    await bus.transfer([0x01])
    await bus.clocks(window - 500)
    assert flag(dut, WDT_BITE) == 0
    await bus.clocks(1000)
    assert flag(dut, WDT_BITE) == 1 and flag(dut, ALERT) == 1
    # A later kick does not clear the sticky bite; CLR does
    await bus.transfer([0x02])
    assert flag(dut, WDT_BITE) == 1
    await bus.clear()
    assert flags(dut) == 0
    await bus.clocks(window - 500)
    assert flag(dut, WDT_BITE) == 0, "CLR must restart the watchdog window"


@cocotb.test()
async def test_bad_transactions_do_not_kick(dut):
    """Partial bytes and glitched transactions are not valid kicks."""
    bus = await start(dut, wdt_en=1, tsel=0)
    window = WDT_WINDOW[0]
    for _ in range(5):
        await bus.clocks(window // 5)
        await bus.transfer([0xAA], bits=7)
    assert flag(dut, WDT_BITE) == 1
    assert flag(dut, FRAME_ERR) == 1


@cocotb.test()
async def test_empty_cs_does_not_kick(dut):
    bus = await start(dut, wdt_en=1, tsel=0)
    window = WDT_WINDOW[0]
    for _ in range(5):
        await bus.clocks(window // 5)
        bus.set(CS_N, 0)
        await bus.clocks(20)
        bus.set(CS_N, 1)
    await bus.clocks(500)
    assert flag(dut, WDT_BITE) == 1
    assert flags(dut) == (1 << WDT_BITE) | (1 << ALERT)


@cocotb.test()
async def test_watchdog_disabled(dut):
    bus = await start(dut, wdt_en=0, tsel=0)
    await bus.clocks(2 * WDT_WINDOW[0])
    assert flag(dut, WDT_BITE) == 0 and flag(dut, WDT_WARN) == 0
    assert flags(dut) == 0


@cocotb.test()
async def test_timeout_select(dut):
    """TSEL=01 stretches the watchdog window to 2^16 clocks."""
    bus = await start(dut, wdt_en=1, tsel=1)
    window = WDT_WINDOW[1]
    await bus.clocks(WDT_WINDOW[0] * 2)
    assert flag(dut, WDT_BITE) == 0
    await bus.clocks(window - WDT_WINDOW[0] * 2 - 500)
    assert flag(dut, WDT_BITE) == 0
    await bus.clocks(1000)
    assert flag(dut, WDT_BITE) == 1
