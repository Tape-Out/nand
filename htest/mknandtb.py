"""nand 的行为测试台：ONFI 8-bit 异步 NAND 模型（Reset / Read ID / Page Program / Page Read / WP / Hsiao ECC / IRQ_SET）。"""
import json
import pathlib
import sys

out = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".")
out.mkdir(parents=True, exist_ok=True)
cfg = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
label = cfg.get("label", "")
k = cfg.get("knobs", {})
div = int(k.get("div", 2))
ecc = bool(k.get("ecc", False))
wp = bool(k.get("wp", False))
cap_val = (int(wp) << 1) | int(ecc)

txt = f'''package Nand{label}Tb;

import Vector::*;
import RegFile::*;
import StmtFSM::*;
import RegIf::*;
import Nand::*;

(* synthesize *)
module mkNand{label}Tb(Empty);
  NandIfc#(8, 32, {div}) dut <- mkNand(NandCfg {{
    ecc: {str(ecc).title()},
    wp: {str(wp).title()}
  }});

  // ONFI 8-bit NAND flash behavioral model
  Reg#(Bit#(1))  wePrev  <- mkReg(1);
  Reg#(Bit#(1))  rePrev  <- mkReg(1);
  Reg#(Bit#(8))  lastCmd <- mkReg(0);
  Reg#(Bit#(8))  addrCol <- mkReg(0);
  Reg#(Bit#(3))  addrCnt <- mkReg(0);
  Reg#(Bit#(8))  rdIdx   <- mkReg(0);
  Reg#(Bit#(8))  wrIdx   <- mkReg(0);
  Reg#(UInt#(6)) busyCnt <- mkReg(0);
  Reg#(Bit#(8))  dqOutM  <- mkReg(0);
  RegFile#(Bit#(4), Bit#(8)) pageMem <- mkRegFileFull;

  function Bit#(8) idByte(Bit#(8) ix);
    case (ix)
      0: return 8'h2C;
      1: return 8'hDA;
      2: return 8'h90;
      3: return 8'h95;
      default: return 8'h00;
    endcase
  endfunction

  rule chip;
    let ce_n = dut.flash.ce_n;
    let cle  = dut.flash.cle;
    let ale  = dut.flash.ale;
    let we_n = dut.flash.we_n;
    let re_n = dut.flash.re_n;
    let dq_o = dut.flash.dq_o;

    UInt#(6) nbusy = (busyCnt > 0) ? (busyCnt - 1) : 0;
    Bit#(8)  nrd   = rdIdx;

    if (ce_n == 0) begin
      if (wePrev == 0 && we_n == 1) begin
        if (cle == 1) begin
          lastCmd <= dq_o;
          if (dq_o == 8'hFF) begin
            nbusy = 8;
          end else if (dq_o == 8'h90 || dq_o == 8'h00) begin
            addrCnt <= 0;
            nrd      = 0;
          end else if (dq_o == 8'h80) begin
            addrCnt <= 0;
            wrIdx   <= 0;
          end else if (dq_o == 8'h10 && dut.flash.wp_n == 1) begin
            nbusy = 10;
          end
        end else if (ale == 1) begin
          if (addrCnt == 0) addrCol <= dq_o;
          addrCnt <= addrCnt + 1;
        end else if (lastCmd == 8'h80 && dut.flash.wp_n == 1) begin
          Bit#(4) wix = truncate(addrCol + wrIdx);
          pageMem.upd(wix, dq_o);
          wrIdx <= wrIdx + 1;
        end
      end

      if (rePrev == 0 && re_n == 1) begin
        if (lastCmd == 8'h90 || lastCmd == 8'h00) begin
          nrd = nrd + 1;
        end
      end
    end

    busyCnt <= nbusy;
    rdIdx   <= nrd;

    wePrev <= we_n;
    rePrev <= re_n;
    Bit#(4) rix = truncate(addrCol + rdIdx);
    Bit#(8) curRd = (lastCmd == 8'h90) ? idByte(rdIdx) : pageMem.sub(rix);
    dut.flash.inputs(busyCnt == 0 ? 1 : 0, curRd);
  endrule

  Reg#(Bit#(32)) rv  <- mkReg(0);
  Reg#(Bool)     bad <- mkReg(False);
  Reg#(Bit#(32)) cyc <- mkReg(0);

  function Action wr(Bit#(8) a, Bit#(32) v) = action
    let _ <- dut.regs.access(RegReq {{ addr: a, write: True, wdata: v, wstrb: 4'hF }});
  endaction;
  function Action rd(Bit#(8) a) = action
    let x <- dut.regs.access(RegReq {{ addr: a, write: False, wdata: 0, wstrb: 4'hF }});
    rv <= x.rdata;
  endaction;
  function Action chk(String what, Bit#(32) got, Bit#(32) want) = action
    if (got != want) begin
      $display("FAIL %s: got %08h want %08h", what, got, want);
      bad <= True;
    end
  endaction;

  function Stmt waitDone = seq
    rd(8'h18);
    while ((rv & 4) == 0) action
      rd(8'h18);
    endaction
    wr(8'h18, 4);
  endseq;

  function Stmt waitRb = seq
    rd(8'h18);
    while ((rv & 2) == 0) action
      rd(8'h18);
    endaction
  endseq;

  Stmt test = seq
    rd(8'hF4); chk("arch_id", rv, 32'h0600_0026);
    rd(8'hF8); chk("cap", rv, 32'h{cap_val:08X});
    rd(8'hFC); chk("version", rv, 32'h0003_0000);

    // Enable CE#, IRQ and ECC
    wr(8'h00, 32'h0000_000E); // ce_n=0, wp_n=1, irq_en=1, ecc_en=1

    // Reset 0xFF
    wr(8'h04, 32'hFF); waitDone; waitRb;
    wr(8'h18, 32'h0C);

    // Read ID 0x90 @ addr 0x00 -> 2C DA
    wr(8'h04, 32'h90); waitDone;
    wr(8'h08, 32'h00); waitDone;
    wr(8'h10, 1); waitDone; rd(8'h14); chk("id0", rv & 32'hFF, 32'h2C);
    wr(8'h10, 1); waitDone; rd(8'h14); chk("id1", rv & 32'hFF, 32'hDA);

    // Program 4 bytes at col 2: 0x11, 0x22, 0x33, 0x44
    wr(8'h04, 32'h80); waitDone;
    wr(8'h08, 32'h02); waitDone;
    wr(8'h0C, 32'h11); waitDone;
    wr(8'h0C, 32'h22); waitDone;
    wr(8'h0C, 32'h33); waitDone;
    wr(8'h0C, 32'h44); waitDone;
    wr(8'h04, 32'h10); waitDone; waitRb;

    // Read back col 2
    wr(8'h04, 32'h00); waitDone;
    wr(8'h08, 32'h02); waitDone;
    wr(8'h10, 1); waitDone; rd(8'h14);
    if ({str(wp).title()}) action
      if ((rv & 32'hFF) == 32'h11) begin $display("FAIL wp allowed write0"); bad <= True; end
    endaction else chk("read0", rv & 32'hFF, 32'h11);
    wr(8'h10, 1); waitDone; rd(8'h14);
    if ({str(wp).title()}) action
      if ((rv & 32'hFF) == 32'h22) begin $display("FAIL wp allowed write1"); bad <= True; end
    endaction else chk("read1", rv & 32'hFF, 32'h22);

    // ECC test
    if ({str(ecc).title()}) seq
      wr(8'h1C, 32'hCAFE_BABE);
      wr(8'h20, 1);
      rd(8'h24); chk("ecc sbe dec", rv, 32'hCAFE_BABE);
      rd(8'h28); chk("ecc sbe sts", rv & 3, 1);
      wr(8'h20, 3);
      rd(8'h28); chk("ecc dbe sts", rv & 3, 2);
    endseq

    // IRQ_SET test
    wr(8'h18, 32'h0C);
    chk("irq low before set", zeroExtend(pack(dut.irq)), 0);
    wr(8'h2C, 1);
    delay(1);
    chk("irq high after set", zeroExtend(pack(dut.irq)), 1);
    wr(8'h18, 32'h0C);
    chk("irq low after woclr", zeroExtend(pack(dut.irq)), 0);
  endseq;

  FSM fsm <- mkFSM(test);
  Reg#(Bool) started <- mkReg(False);

  rule go (!started);
    started <= True;
    fsm.start;
  endrule

  rule tick;
    cyc <= cyc + 1;
    if (cyc > 200000) begin
      $display("TIMEOUT");
      $finish(1);
    end
  endrule

  rule fin (started && fsm.done);
    if (bad) $display("FAILED");
    else $display("PASS nand div={div} ecc={ecc} wp={wp}");
    $finish(bad ? 1 : 0);
  endrule
endmodule

endpackage
'''
(out / f"Nand{label}Tb.bsv").write_text(txt, encoding="utf-8")
print(f"  nand 行为测试台就位：div={div} ecc={ecc} wp={wp}")
