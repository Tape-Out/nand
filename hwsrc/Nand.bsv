package Nand;

import RegIf::*;
import Ecc::*;
import NandRegs::*;

typedef struct {
  Bool ecc;
  Bool wp;
} NandCfg;

interface NandPins;
  (* always_ready, result = "ce_n" *)  method Bit#(1) ce_n;
  (* always_ready, result = "cle" *)   method Bit#(1) cle;
  (* always_ready, result = "ale" *)   method Bit#(1) ale;
  (* always_ready, result = "we_n" *)  method Bit#(1) we_n;
  (* always_ready, result = "re_n" *)  method Bit#(1) re_n;
  (* always_ready, result = "wp_n" *)  method Bit#(1) wp_n;
  (* always_ready, result = "dq_o" *)  method Bit#(8) dq_o;
  (* always_ready, result = "dq_oe" *) method Bit#(1) dq_oe;
  (* always_ready, always_enabled, prefix = "" *)
  method Action inputs((* port = "rb_n" *) Bit#(1) rb_n, (* port = "dq_i" *) Bit#(8) dq_i);
endinterface

interface NandIfc#(numeric type aw, numeric type dw, numeric type div);
  interface RegIf#(aw, dw) regs;
  interface NandPins       flash;
  (* always_ready *) method Bool irq;
endinterface

typedef enum { Idle, Setup, Pulse, Hold } Phase deriving (Bits, Eq);
typedef enum { OpCmd, OpAddr, OpWr, OpRd } OpKind deriving (Bits, Eq);

module mkNand#(NandCfg cfg)(NandIfc#(aw, dw, div))
    provisos (Mul#(TDiv#(dw, 8), 8, dw), Add#(_a, 8, aw),
              Add#(_b, 1, dw), Add#(_c, 2, dw), Add#(_d, 7, dw), Add#(_e, 8, dw), Add#(_f, 32, dw));

  NandRegsIfc#(aw, dw) r <- mkNandRegs(NandRegsCfg { ecc: cfg.ecc });

  Integer dly = valueOf(div);

  Reg#(Phase)    ph      <- mkReg(Idle);
  Reg#(OpKind)   op      <- mkReg(OpCmd);
  Reg#(Bit#(8))  txB     <- mkReg(0);
  Reg#(Bit#(8))  rxB     <- mkReg(0);
  Reg#(UInt#(4)) cnt     <- mkReg(0);
  Reg#(Bit#(1))  cleR    <- mkReg(0);
  Reg#(Bit#(1))  aleR    <- mkReg(0);
  Reg#(Bit#(1))  weR     <- mkReg(1);
  Reg#(Bit#(1))  reR     <- mkReg(1);
  Reg#(Bit#(8))  dqOutR  <- mkReg(0);
  Reg#(Bit#(1))  dqOeR   <- mkReg(0);
  Reg#(Bit#(1))  rbPrev  <- mkReg(1);
  Reg#(Bool)     doneEv  <- mkReg(False);
  Reg#(Bool)     rbEv    <- mkReg(False);

  Reg#(Bool)     reqV[2] <- mkCReg(2, False);
  Reg#(OpKind)   reqOp[2] <- mkCReg(2, OpCmd);
  Reg#(Bit#(8))  reqB[2] <- mkCReg(2, 0);
  Reg#(Bool)     injPend[2] <- mkCReg(2, False);

  Wire#(Bit#(1)) rbIn    <- mkBypassWire;
  Wire#(Bit#(8)) dqIn    <- mkBypassWire;

  Bool wpActive = cfg.wp || (r.ctrl_wp_n == 0);

  rule mark;
    if (r.cmd_wr) begin
      reqV[1]  <= True;
      reqOp[1] <= OpCmd;
      reqB[1]  <= r.cmd_wr_val;
    end else if (r.addr_wr) begin
      reqV[1]  <= True;
      reqOp[1] <= OpAddr;
      reqB[1]  <= r.addr_wr_val;
    end else if (r.data_wr_wr) begin
      reqV[1]  <= True;
      reqOp[1] <= OpWr;
      reqB[1]  <= r.data_wr_wr_val;
    end else if (r.data_rd_wr && r.data_rd_wr_val == 1) begin
      reqV[1]  <= True;
      reqOp[1] <= OpRd;
      reqB[1]  <= 0;
    end
    if (r.irq_set_wr && r.irq_set_wr_val == 1) injPend[1] <= True;
  endrule

  rule show;
    r.rdata_in(rxB);
    r.sts_busy_in((ph != Idle) ? 1 : 0);
    r.sts_rb_n_in(rbIn);
    if (doneEv || injPend[0]) r.sts_done_set(1);
    if (rbEv) r.sts_rb_rise_set(1);
    if (cfg.ecc && r.ctrl_ecc_en == 1) begin
      Bit#(39) cw = eccEncode32(r.ecc_wdata);
      Bit#(39) mask = (r.ecc_inj == 2'd3) ? 39'h3 : ((r.ecc_inj == 2'd1) ? 39'h1 : 39'h0);
      Bit#(39) cor = cw ^ mask;
      match {.dec, .ce, .ue} = eccDecode32(cor);
      r.ecc_dec_in(dec);
      r.ecc_sts_sbe_in(pack(ce));
      r.ecc_sts_dbe_in(pack(ue));
      r.ecc_sts_par_in(cw[38:32]);
    end
    r.arch_id_in(32'h0600_0026);
    r.cap_in({30'b0, pack(cfg.wp), pack(cfg.ecc)});
    r.version_in(32'h0003_0000);
  endrule

  rule step;
    Phase    nph   = ph;
    OpKind   nop   = op;
    Bit#(8)  ntx   = txB;
    Bit#(8)  nrx   = rxB;
    UInt#(4) ncnt  = cnt;
    Bit#(1)  ncle  = cleR;
    Bit#(1)  nale  = aleR;
    Bit#(1)  nwe   = weR;
    Bit#(1)  nre   = reR;
    Bit#(8)  ndqo  = dqOutR;
    Bit#(1)  ndqoe = dqOeR;
    Bool     ndone = False;

    case (ph)
      Idle: begin
        ncle = 0; nale = 0; nwe = 1; nre = 1; ndqoe = 0;
        if (reqV[0]) begin
          Bool blocked = wpActive && (reqOp[0] == OpWr || (reqOp[0] == OpCmd && (reqB[0] == 8'h80 || reqB[0] == 8'h10)));
          if (blocked) begin
            ndone = True;
          end else begin
            nph   = Setup;
            nop   = reqOp[0];
            ntx   = reqB[0];
            ncnt  = fromInteger(dly - 1);
            ncle  = (reqOp[0] == OpCmd) ? 1 : 0;
            nale  = (reqOp[0] == OpAddr) ? 1 : 0;
            ndqo  = reqB[0];
            ndqoe = (reqOp[0] == OpRd) ? 0 : 1;
          end
        end
      end
      Setup: begin
        if (cnt == 0) begin
          nph  = Pulse;
          ncnt = fromInteger(dly - 1);
          nwe  = (op == OpRd) ? 1 : 0;
          nre  = (op == OpRd) ? 0 : 1;
        end else ncnt = cnt - 1;
      end
      Pulse: begin
        if (cnt == 0) begin
          nph  = Hold;
          ncnt = fromInteger(dly - 1);
          nwe  = 1;
          nre  = 1;
          if (op == OpRd) nrx = dqIn;
        end else ncnt = cnt - 1;
      end
      Hold: begin
        if (cnt == 0) begin
          nph   = Idle;
          ncle  = 0;
          nale  = 0;
          ndqoe = 0;
          ndone = True;
        end else ncnt = cnt - 1;
      end
    endcase

    ph <= nph; op <= nop; txB <= ntx; rxB <= nrx; cnt <= ncnt;
    cleR <= ncle; aleR <= nale; weR <= nwe; reR <= nre;
    dqOutR <= ndqo; dqOeR <= ndqoe;
    rbPrev <= rbIn;
    doneEv <= ndone;
    rbEv   <= (rbPrev == 0 && rbIn == 1);
    reqV[0] <= False;
    injPend[0] <= False;
  endrule

  interface regs = r.regs;

  interface NandPins flash;
    method Bit#(1) ce_n  = r.ctrl_ce_n;
    method Bit#(1) cle   = cleR;
    method Bit#(1) ale   = aleR;
    method Bit#(1) we_n  = weR;
    method Bit#(1) re_n  = reR;
    method Bit#(1) wp_n  = wpActive ? 0 : 1;
    method Bit#(8) dq_o  = dqOutR;
    method Bit#(1) dq_oe = dqOeR;
    method Action inputs(Bit#(1) rb_n, Bit#(8) dq_i);
      rbIn <= rb_n;
      dqIn <= dq_i;
    endmethod
  endinterface

  method Bool irq = (r.ctrl_irq_en == 1) && ((r.sts_done == 1) || (r.sts_rb_rise == 1));
endmodule

endpackage
