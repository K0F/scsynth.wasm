// kof_dj_mixer — 4-Deck Live Overlay Mixer + Shared Master FX & Glue Compressor
// License: CC BY-SA 4.0 (Kryštof Pešek / kof & Techné)
// Reads 4 private stereo buses (10, 12, 14, 16) from Decks A, B, C, D,
// applies click-free Lag faders, Pioneer/Xone bipolar RLPF/RHPF DJ filters,
// club-curve X/THRU/Y crossfader, stereo dotted dub delay send, and a shared
// Master FX Chain: FreeVerb2 -> Master Filter -> Tape Drive -> Compander Glue -> Limiter.
(
SynthDef(\kof_dj_mixer, {
  |out=0,
   bus0=10, bus1=12, bus2=14, bus3=16,
   gain0=0.85, gain1=0.85, gain2=0.85, gain3=0.85,
   flt0=0.0, flt1=0.0, flt2=0.0, flt3=0.0,
   dub0=0.0, dub1=0.0, dub2=0.0, dub3=0.0,
   xf0= -1.0, xf1=1.0, xf2= -1.0, xf3=1.0,
   xfade=0.0,
   dubTime=0.375, dubFb=0.45,
   revMix=0.14, revRoom=0.62,
   mFlt=0.0, mDrive=1.15,
   compAmt=0.55, compThresh=0.35,
   masterGain=0.90|

  var buses = [bus0, bus1, bus2, bus3];
  var gains = [gain0, gain1, gain2, gain3];
  var flts  = [flt0, flt1, flt2, flt3];
  var dubs  = [dub0, dub1, dub2, dub3];
  var xfs   = [xf0, xf1, xf2, xf3];

  var xp = (Lag.kr(xfade.clip(-1.0, 1.0), 0.025) + 1.0) * 0.5;
  var wX = ((1.0 - xp) * 2.0).clip(0.0, 1.0).sqrt;
  var wY = (xp * 2.0).clip(0.0, 1.0).sqrt;

  var dryMix = [0.0, 0.0];
  var dubBus = [0.0, 0.0];
  var dt, fb, decayT, dubL, dubR, dubOut;
  var sumSig, rMix, rRoom, revSig;
  var mf, mLpF, mHpF, mLpW, mHpW;
  var drv, cAmt, cThr, slopeAbove, makeup, comped, master;

  4.do { |i|
    var sig = In.ar(buses[i], 2);
    var g   = Lag.kr(gains[i].clip(0.0, 1.5), 0.03);
    var f   = Lag.kr(flts[i].clip(-1.0, 1.0), 0.03);
    var d   = Lag.kr(dubs[i].clip(0.0, 1.0), 0.04);
    var xf  = xfs[i];

    // Bipolar DJ filter: negative -> RLPF (19k..75 Hz), positive -> RHPF (28..8.5k Hz), 0 -> dry
    var lpFreq = f.clip(-1.0, 0.0).linexp(-1.0, 0.0, 75.0, 19000.0);
    var hpFreq = f.clip(0.0, 1.0).linexp(0.0, 1.0, 28.0, 8500.0);
    var lpWet  = (f.neg * 6.0).clip(0.0, 1.0);
    var hpWet  = (f * 6.0).clip(0.0, 1.0);
    var lpSig  = RLPF.ar(sig, lpFreq, 0.48);
    var hpSig  = RHPF.ar(sig, hpFreq, 0.48);

    // Branchless club crossfader gain (-1 = X, 0 = THRU, +1 = Y)
    var isX = (xf < -0.5);
    var isY = (xf > 0.5);
    var xfGain = (isX * wX) + (isY * wY) + ((1.0 - isX - isY) * 1.0);

    sig = LinXFade2.ar(sig, lpSig, (lpWet * 2.0) - 1.0);
    sig = LinXFade2.ar(sig, hpSig, (hpWet * 2.0) - 1.0);
    sig = sig * g;

    dubBus = dubBus + (sig * d);
    dryMix = dryMix + (sig * xfGain);
  };

  // 1. Tempo-syncable stereo dotted-eighth Dub Echo return
  dt = Lag.kr(dubTime.clip(0.05, 1.5), 0.08);
  fb = Lag.kr(dubFb.clip(0.0, 0.90), 0.05);
  decayT = dt * (1.2 + (fb * 10.0));
  dubL = CombL.ar(dubBus[0] + (dubBus[1] * 0.25), 1.6, dt, decayT);
  dubR = CombL.ar(dubBus[1] + (dubBus[0] * 0.25), 1.6, (dt * 0.75).clip(0.04, 1.55), decayT);
  dubOut = HPF.ar(LPF.ar([dubL, dubR], 3600.0), 110.0) * 0.55;

  sumSig = LeakDC.ar(dryMix + dubOut);

  // 2. Shared Master Reverb (FreeVerb2 stereo space)
  rMix  = Lag.kr(revMix.clip(0.0, 0.85), 0.04);
  rRoom = Lag.kr(revRoom.clip(0.1, 0.98), 0.06);
  revSig = FreeVerb2.ar(sumSig[0], sumSig[1], mix: rMix, room: rRoom, damp: 0.45);

  // 3. Master Bipolar DJ Filter (global drops & transitions)
  mf   = Lag.kr(mFlt.clip(-1.0, 1.0), 0.03);
  mLpF = mf.clip(-1.0, 0.0).linexp(-1.0, 0.0, 70.0, 19000.0);
  mHpF = mf.clip(0.0, 1.0).linexp(0.0, 1.0, 26.0, 8000.0);
  mLpW = (mf.neg * 6.0).clip(0.0, 1.0);
  mHpW = (mf * 6.0).clip(0.0, 1.0);
  revSig = LinXFade2.ar(revSig, RLPF.ar(revSig, mLpF, 0.50), (mLpW * 2.0) - 1.0);
  revSig = LinXFade2.ar(revSig, RHPF.ar(revSig, mHpF, 0.50), (mHpW * 2.0) - 1.0);

  // 4. Master Tape Drive (normalized soft saturation)
  drv = Lag.kr(mDrive.clip(0.6, 4.5), 0.04);
  revSig = (revSig * drv).tanh / drv.tanh.max(0.25);

  // 5. Shared Master Glue Bus Compressor (Compander + automatic makeup)
  cAmt = Lag.kr(compAmt.clip(0.0, 1.0), 0.04);
  cThr = Lag.kr(compThresh.clip(0.08, 0.90), 0.04);
  slopeAbove = 1.0 - (cAmt * 0.82); // 1:1 (off) up to ~5.5:1 punchy glue
  makeup = 1.0 + (cAmt * (1.0 - cThr) * 0.95);
  comped = Compander.ar(
    revSig, revSig,
    thresh: cThr,
    slopeBelow: 1.0,
    slopeAbove: slopeAbove,
    clampTime: 0.012,
    relaxTime: 0.14
  ) * makeup;

  // 6. Final Master Gain & Brickwall Limiter
  master = LeakDC.ar(comped) * Lag.kr(masterGain.clip(0.0, 1.5), 0.03);
  master = Limiter.ar(master.tanh, 0.96, 0.01);
  Out.ar(out, master);
}).writeDefFile(thisProcess.argv[0] ?? ".");
0.exit;
)
