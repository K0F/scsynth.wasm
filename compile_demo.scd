(
var outDir = "/home/kof/src/sc-wasm-demo/synthdefs";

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
    sig = Splay.ar(sig, spread, amp);
    Out.ar(out, sig.tanh);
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
    sig = Splay.ar(sig, spread, amp);
    Out.ar(out, sig.tanh);
}).writeDefFile(outDir);

"WROTE SYNTHDEFS OK".postln;
0.exit;
)
