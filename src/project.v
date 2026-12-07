/*
 * Copyright (c) 2026
 * SPDX-License-Identifier: Apache-2.0
 *
 * Hardware SPI Bus Anomaly & Watchdog Monitor
 *
 * A passive monitor that listens to an SPI bus (SCLK, MOSI, CS_N), decodes the
 * bytes on MOSI (SPI mode 0 / 3, MSB first) and raises sticky flags when the
 * bus misbehaves. A watchdog timer expects a complete, error-free SPI
 * transaction (the "kick") within a selectable window, and bites if the bus
 * master stops talking or only produces broken transactions.
 *
 * Clock 10 MHz. All bus inputs pass through 2-flop synchronizers, so each SCLK
 * phase must last at least 2 system clocks (SCLK <= 2.5 MHz, 1 MHz recommended).
 *
 *   ui_in[0]    : SCLK    (monitored)
 *   ui_in[1]    : MOSI    (monitored)
 *   ui_in[2]    : CS_N    (monitored, active low)
 *   ui_in[3]    : VIEW    0: uio = last received byte, 1: uio = anomaly counter
 *   ui_in[5:4]  : TSEL    timeout select (see table below)
 *   ui_in[6]    : CLR     high clears all flags, the anomaly counter and the watchdog
 *   ui_in[7]    : WDT_EN  1 enables the watchdog
 *
 *   uo_out[0]   : ALERT        OR of all sticky flags
 *   uo_out[1]   : WDT_BITE     watchdog expired (sticky)
 *   uo_out[2]   : FRAME_ERR    CS_N rose with a partial byte (sticky)
 *   uo_out[3]   : CS_TIMEOUT   CS_N held low too long (sticky)
 *   uo_out[4]   : SPURIOUS_CLK SCLK toggled while CS_N was high (sticky)
 *   uo_out[5]   : GLITCH       SCLK phase shorter than 2 clocks during a transaction (sticky)
 *   uo_out[6]   : BUS_ACTIVE   CS_N is low (live)
 *   uo_out[7]   : WDT_WARN     half of the watchdog window has passed without a kick (live)
 *
 *   uio_out[7:0]: last received byte or anomaly counter (all uio pins are outputs)
 *
 *   TSEL | watchdog window      | CS_N low timeout
 *   -----+----------------------+---------------------
 *    00  | 2^14 clk (1.64 ms)   | 2^12 clk (0.41 ms)
 *    01  | 2^16 clk (6.55 ms)   | 2^14 clk (1.64 ms)
 *    10  | 2^18 clk (26.2 ms)   | 2^16 clk (6.55 ms)
 *    11  | 2^20 clk (104.9 ms)  | 2^18 clk (26.2 ms)
 */

`default_nettype none

module tt_um_ayushms_spi_watchdog (
    input  wire [7:0] ui_in,    // Dedicated inputs
    output wire [7:0] uo_out,   // Dedicated outputs
    input  wire [7:0] uio_in,   // IOs: Input path
    output wire [7:0] uio_out,  // IOs: Output path
    output wire [7:0] uio_oe,   // IOs: Enable path (active high: 0=input, 1=output)
    input  wire       ena,      // always 1 when the design is powered, so you can ignore it
    input  wire       clk,      // clock
    input  wire       rst_n     // reset_n - low to reset
);

  wire       view   = ui_in[3];
  wire [1:0] tsel   = ui_in[5:4];
  wire       wdt_en = ui_in[7];

  // ---------------------------------------------------------------------------
  // Input synchronizers. The SCLK and CS_N chains start at the current pin
  // level after reset, so a bus that idles high does not look like an edge.
  // ---------------------------------------------------------------------------
  reg [2:0] sclk_s;
  reg [2:0] cs_s;
  reg [1:0] mosi_s;
  reg [1:0] clr_s;

  always @(posedge clk) begin
    if (!rst_n) begin
      sclk_s <= {3{ui_in[0]}};
      cs_s   <= {3{ui_in[2]}};
      mosi_s <= 2'b00;
      clr_s  <= 2'b00;
    end else begin
      sclk_s <= {sclk_s[1:0], ui_in[0]};
      cs_s   <= {cs_s[1:0], ui_in[2]};
      mosi_s <= {mosi_s[0], ui_in[1]};
      clr_s  <= {clr_s[0], ui_in[6]};
    end
  end

  wire mosi      = mosi_s[1];
  wire clr       = clr_s[1];
  wire sclk_rise = sclk_s[1] & ~sclk_s[2];
  wire sclk_edge = sclk_s[1] ^ sclk_s[2];
  wire cs_active = ~cs_s[1];
  wire cs_fall   = ~cs_s[1] & cs_s[2];
  wire cs_rise   = cs_s[1] & ~cs_s[2];

  // ---------------------------------------------------------------------------
  // Registers
  // ---------------------------------------------------------------------------
  reg [1:0]  phase_cnt;   // clocks since the last SCLK edge (saturates at 3)
  reg [2:0]  bit_cnt;     // bits received in the current byte
  reg [6:0]  shreg;       // MOSI shift register (MSB first)
  reg [7:0]  last_byte;   // last complete byte
  reg        got_byte;    // at least one complete byte in this transaction
  reg        txn_bad;     // glitch or timeout seen in this transaction
  reg        cs_to_seen;  // CS timeout already reported for this transaction
  reg [18:0] cs_cnt;      // clocks CS_N has been low
  reg [20:0] wdt_cnt;     // clocks since the last kick
  reg [7:0]  anom_cnt;    // saturating anomaly event counter

  reg f_bite, f_frame, f_cs_to, f_spur, f_glitch;

  // ---------------------------------------------------------------------------
  // Timeout compare (counter >= 2^n), done on the upper bits so that changing
  // TSEL while counting still gives the right answer.
  // ---------------------------------------------------------------------------
  reg wdt_full, wdt_half, cs_full;
  always @(*) begin
    case (tsel)
      2'd0: begin wdt_full = |wdt_cnt[20:14]; wdt_half = |wdt_cnt[20:13]; cs_full = |cs_cnt[18:12]; end
      2'd1: begin wdt_full = |wdt_cnt[20:16]; wdt_half = |wdt_cnt[20:15]; cs_full = |cs_cnt[18:14]; end
      2'd2: begin wdt_full = |wdt_cnt[20:18]; wdt_half = |wdt_cnt[20:17]; cs_full = |cs_cnt[18:16]; end
      default: begin wdt_full = wdt_cnt[20]; wdt_half = |wdt_cnt[20:19]; cs_full = cs_cnt[18]; end
    endcase
  end

  // ---------------------------------------------------------------------------
  // Anomaly events (single-cycle)
  // ---------------------------------------------------------------------------
  wire spur_evt   = sclk_edge & ~cs_active;
  wire glitch_evt = sclk_edge & cs_active & (phase_cnt == 2'd0);
  wire frame_evt  = cs_rise & (bit_cnt != 3'd0);
  wire cs_to_evt  = cs_active & cs_full & ~cs_to_seen;
  wire bite_evt   = wdt_en & wdt_full & ~f_bite;
  wire any_evt    = spur_evt | glitch_evt | frame_evt | cs_to_evt | bite_evt;

  // A kick is a transaction that ends on a byte boundary, carried at least one
  // byte, and had no glitch or timeout.
  wire kick = cs_rise & (bit_cnt == 3'd0) & got_byte & ~txn_bad;

  always @(posedge clk) begin
    if (!rst_n) begin
      phase_cnt  <= 2'd3;
      bit_cnt    <= 3'd0;
      shreg      <= 7'd0;
      last_byte  <= 8'd0;
      got_byte   <= 1'b0;
      txn_bad    <= 1'b0;
      cs_to_seen <= 1'b0;
      cs_cnt     <= 19'd0;
      wdt_cnt    <= 21'd0;
      anom_cnt   <= 8'd0;
      f_bite     <= 1'b0;
      f_frame    <= 1'b0;
      f_cs_to    <= 1'b0;
      f_spur     <= 1'b0;
      f_glitch   <= 1'b0;
    end else begin
      // SCLK phase length
      if (sclk_edge)               phase_cnt <= 2'd0;
      else if (phase_cnt != 2'd3)  phase_cnt <= phase_cnt + 2'd1;

      // SPI byte decoder
      if (cs_fall) begin
        bit_cnt    <= 3'd0;
        got_byte   <= 1'b0;
        txn_bad    <= 1'b0;
        cs_to_seen <= 1'b0;
      end else begin
        if (cs_active && sclk_rise) begin
          shreg   <= {shreg[5:0], mosi};
          bit_cnt <= bit_cnt + 3'd1;
          if (bit_cnt == 3'd7) begin
            last_byte <= {shreg, mosi};
            got_byte  <= 1'b1;
          end
        end
        if (glitch_evt | cs_to_evt) txn_bad <= 1'b1;
        if (cs_to_evt)              cs_to_seen <= 1'b1;
      end

      // CS_N low-time counter
      if (!cs_active)        cs_cnt <= 19'd0;
      else if (!cs_cnt[18])  cs_cnt <= cs_cnt + 19'd1;

      // Watchdog counter
      if (!wdt_en || clr || kick) wdt_cnt <= 21'd0;
      else if (!wdt_cnt[20])      wdt_cnt <= wdt_cnt + 21'd1;

      // Sticky flags and anomaly counter
      if (clr) begin
        f_bite   <= 1'b0;
        f_frame  <= 1'b0;
        f_cs_to  <= 1'b0;
        f_spur   <= 1'b0;
        f_glitch <= 1'b0;
        anom_cnt <= 8'd0;
      end else begin
        if (bite_evt)   f_bite   <= 1'b1;
        if (frame_evt)  f_frame  <= 1'b1;
        if (cs_to_evt)  f_cs_to  <= 1'b1;
        if (spur_evt)   f_spur   <= 1'b1;
        if (glitch_evt) f_glitch <= 1'b1;
        if (any_evt && anom_cnt != 8'hFF) anom_cnt <= anom_cnt + 8'd1;
      end
    end
  end

  wire alert = f_bite | f_frame | f_cs_to | f_spur | f_glitch;
  wire warn  = wdt_en & wdt_half;

  assign uo_out  = {warn, cs_active, f_glitch, f_spur, f_cs_to, f_frame, f_bite, alert};
  assign uio_out = view ? anom_cnt : last_byte;
  assign uio_oe  = 8'hFF;

  // List all unused inputs to prevent warnings
  wire _unused = &{ena, uio_in, 1'b0};

endmodule
