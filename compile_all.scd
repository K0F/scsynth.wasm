(
// compile_all.scd — compiles 5 core-UGen sketches from sketches/ into binary .scsyndef files
// License: CC BY-SA 4.0 (Kryštof Pešek / kof)
var outDir = "OUT_DIR".getenv ? "./synthdefs";

// 1) 1501119427_Jul27_Thu_kof17.scd (~symbol)
SynthDef(\kof_symbol, { |out=0, tempo=1.5, amp=0.35, spread=0.5|
    var base = Duty.kr([1, 2, 4] * 16 / tempo, 0, Dseq([60, 84, 48].midicps, inf));
    var f = Duty.kr(
        [1, 2, 32] *.x [4, 32, 64] / tempo,
        0,
        Dseq(base / [1, 2, 4, 1.5, 1.333] *.x [1, 2, 1.5, 1.3333], inf)
    );
    var sig = LPF.ar(
        CombN.ar(PinkNoise.ar(1!3) * Pulse.ar(tempo * 4), 2.0, (4 / f).clip(0.0002, 2.0), (1 / tempo).clip(0.05, 4.0)),
        SinOsc.ar(tempo * 4 / (1..3)).range(f / 4, f).clip(40, 16000)
    );
    sig = AllpassL.ar(sig * Pulse.ar(tempo / [0.5, 1, 4]).softclip, 2.0, ([1, 2, 4] / f).clip(0.0002, 2.0), (1 / tempo).clip(0.05, 4.0));
    RandSeed.ar(Impulse.ar(tempo / 32), LFSaw.kr(tempo / 3200).range(1, 1000));
    sig = Normalizer.ar(sig, 0.8, 0.01);
    sig = LeakDC.ar(sig);
    sig = Compander.ar(sig, sig, 0.75, 0.5, 1.0);
    sig = LeakDC.ar(sig);
    Out.ar(out, Splay.ar(sig, spread, amp).tanh);
}).writeDefFile(outDir);

// 2) 1500985784_Jul25_Tue_kof17.scd (~switch1)
SynthDef(\kof_switch1, { |out=0, tempo=1.0, amp=0.35, spread=0.95|
    var sig = [
        LFSaw.ar(50),
        VarSaw.ar(50 * [1, 2, 4, 8]).sum * 0.25,
        WhiteNoise.ar(0.5),
        SinOsc.ar(1500 * (1 + (1 / (1..12))), mul: 0.12).sum
    ];
    var sel = LFSaw.kr(tempo / 4);
    RandSeed.kr(Impulse.kr(tempo / 24), 2021);
    sig = Select.ar(sel.range(0, sig.size - 0.01), sig) * CombN.ar(LFPulse.ar(tempo / [1, 2, 3, 4]), 1/50, 1/50, 1/4);
    sig = CombL.ar(sig, 1/4, 1/4, 4);
    sig = LeakDC.ar(sig);
    Out.ar(out, Splay.ar(sig, spread, amp).tanh);
}).writeDefFile(outDir);

// 3) 1501325628_Jul29_Sat_kof17.scd (~jedna)
SynthDef(\kof_jedna, { |out=0, tempo=4.0, amp=0.35, spread=0.5|
    var oct = TWChoose.kr(Impulse.kr(tempo / 64 ! 3), [0, 1, 2, 3] *.x [0, 12], (8..1), 1);
    var f = TWChoose.kr(Impulse.kr(tempo / 128 ! 3), [60, 64, 67, 65, 71, 61] - 12 + oct, [1, 1, 1, 0.2, 0.1, 0.1], 1).midicps * 4;
    var f1 = f *.x [1, 1.5, 2];
    var f2 = f1 / 4 + 0.01;
    var f3 = f2 + 0.02 * 8;
    var sig =
        SelectX.ar(LFTri.ar(tempo / 32 / [1, 2, 3]).range(0, f1.size - 1), Formant.ar(f1, f2, f3, mul: LFNoise2.kr(tempo / 16 ! 3))) +.x
        SelectX.ar(LFTri.ar(tempo / 16 / [1, 2, 3]).range(0, f1.size - 1), VarSaw.ar(f1, mul: LFNoise2.kr(tempo / 32 ! 3))) *.x
        SelectX.ar(LFTri.ar(tempo / 12 / [1, 2, 3]).range(0, f1.size - 1), SinOsc.ar(f1, f2 / 4, mul: LFNoise2.kr(tempo / 64 ! 3))) / 4;
    sig = CombN.ar(sig, 0.2, (8 / f1).clip(0.0002, 0.2), 1);
    sig = LPF.ar(sig, 1400);
    sig = LeakDC.ar(sig);
    Out.ar(out, Splay.ar(sig, spread, amp).tanh);
}).writeDefFile(outDir);

// 4) 1509803404_Nov04_Sat_kof17.scd (~one — primes)
SynthDef(\kof_primes, { |out=0, tempo=1.5, amp=0.30, spread=0.5|
    var primes = (1..12).nthPrime;
    var mod = Duty.kr(4 * primes / tempo, 0, Dseq([1, 2, 1.5, 1.33333], inf));
    var mod2 = Duty.kr(16 * primes / tempo, 0, Dseq([1, 2, 1.5, 1.33333], inf));
    var env = Decay2.kr(Impulse.kr(4 * tempo / primes), 0.05, 0.05 * primes).max(0.0001) ** (1 / primes);
    var sig = SinOsc.ar(
        (500 /.x [1, 2, 1.5, 4/3, 4, 8] *.x [1, 1.5, 1.333334, 2, 4] / mod * mod2).clip(30, 12000),
        SinOsc.ar(7 * LFNoise2.kr(tempo / 4 / [1, 2, 3, 4]) * env) * env
    );
    sig = sig.abs.pow(LFNoise2.kr(tempo / 16 ! 12).range(0.9, 1.5)) * sig.sign * (env ** 1.2);
    sig = LeakDC.ar(sig);
    Out.ar(out, Splay.ar(sig, spread, amp).tanh);
}).writeDefFile(outDir);

// 5) 1514848789_Jan02_Tue_kof18.scd (~reseter — 50 Hz grid phase modulation)
SynthDef(\kof_reseter50, { |out=0, tempo=1.045, amp=0.30, spread=0.5|
    var mod = Duty.kr(16 / tempo / [1, 2, 3], 0, Dseq([1, 2, 1.5, 1.33333], inf));
    var sig = SinOsc.ar(tempo * 2 / [1, 1.001] / [1, 2, 3, 4]);
    var scope = [
        WhiteNoise.ar(1),
        SinOsc.ar(50),
        BrownNoise.ar(1),
        GrayNoise.ar(1),
        LFSaw.ar(501 / mod),
        PinkNoise.ar(1),
        Pulse.ar(tempo * 4)
    ];
    RandSeed.ar(Impulse.ar(tempo * 50), LFSaw.ar(tempo / 240 / [1, 2, 3, 4]) * 600);
    sig = SinOsc.ar(50, SelectX.ar(sig.range(0, scope.size - 1), scope));
    sig = LeakDC.ar(sig);
    Out.ar(out, Splay.ar(sig, spread, amp).tanh);
}).writeDefFile(outDir);

"COMPILED_5_SYNTHDEFS_OK".postln;
0.exit;
)
