"""Build the controlled chord and silence benchmark used by the review draft."""
import argparse
from pathlib import Path

import numpy as np
import soundfile as sf
from review_auto import scan
from review_publish import project, write
from review_eval import evaluate

def run(out):
    out.mkdir(exist_ok=True)
    # Explicit ground truth and constructed detector errors, with separate arrangements.
    scenes = [
        ("piano-dropout", ["G:min","G:min","Eb:maj","N","Bb:maj"], ["G:min","N","Eb:maj","N","Bb:maj"],
            [[43,55,58,62],[43,55,58,62],[39,55,58,63],[],[46,53,58,62]],0),
        ("guide-tones", ["D:min","G:7","C:maj","N","C:maj"], ["D:min","N","C:maj","N","C:maj"],
            [[38,53,57,62],[43,53,59,62],[36,52,55,60],[72,74,76,79],[36,52,55,60]],1),
        ("same-root", ["C:maj","C:maj","C:min","C:min","N"], ["C:maj","C:min","C:min","N","N"],
            [[36,48,52,55],[36,48,52,55],[36,48,51,55],[36,48,51,55],[]],2),
        ("strong-silence", ["Ab:maj","N","Ab:maj","N","Ab:maj"], ["Ab:maj","N","N","N","Ab:maj"],
            [[44,51,60,68],[],[44,51,60,68],[68,67,70,72],[44,51,60,68]],3),
        ("acoustic-collision", ["C:maj","N","C:maj","N","C:maj"], ["C:maj","N","C:maj","N","C:maj"],
            [[36,48,52,55],[36,48,52,55],[36,48,52,55],[],[36,48,52,55]],4),
    ]
    rate=11025
    span=1.6
    reports=[]
    for name, truth, baseline, voicings, variant in scenes:
        def rows(labels):
            return [dict(start=round(i*span,4),end=round((i+1)*span,4),label=k) for i,k in enumerate(labels)]
        # Individual pitch evidence, including a known negative control in which three
        # chord tones occur as separate, monophonic events over a nominal no-chord span.
        notes=[]
        samples=[]
        t=np.arange(round(rate*span))/rate
        rng=np.random.default_rng(90+variant)
        for i, pitches in enumerate(voicings):
            x=np.zeros_like(t)
            sequential=truth[i]=="N" and pitches
            for j,midi in enumerate(pitches):
                a,b=(j*span/len(pitches),(j+1)*span/len(pitches)) if sequential else (0.,span)
                selected=(t>=a)&(t<b)
                s=t[selected]-a
                freq=440*2**((midi-69)/12)
                gain=(.09 if j else .16) * (1-.06*variant)
                phase=2*np.pi*freq*s+rng.uniform(0,6)
                envelope=np.minimum(1,s/.025)*np.minimum(1,(b-a-s)/.035)*np.exp(-s/(1.7+variant*.9))
                x[selected]+=gain*envelope*(np.sin(phase)+(.09+variant*.045)*np.sin(2*phase)+.06*np.sin(3*phase))
                if not (variant==3 and i==2 and j==3):
                    notes.append(dict(start=round(i*span+a,4),end=round(i*span+b,4),midi=midi))
            if variant==3:
                x+=rng.normal(0,.0002,len(t))
            samples.append(x)
        waveform=np.concatenate(samples).astype(np.float32)
        base=dict(song=dict(duration_sec=8.),chords=rows(baseline))
        votes=[]
        for i,(old,expected) in enumerate(zip(rows(baseline),truth)):
            secondary = expected if (name, i) in {("same-root",1),("piano-dropout",1),("strong-silence",1)} else old["label"]
            if name=="strong-silence" and i==1:
                secondary = "Ab:maj"
            votes.append(dict(old,first=old["label"],second=secondary))
        grid=dict(beats=[i*.4 for i in range(20)], downbeats=[0,1.6,3.2,4.8,6.4])
        cases, totals=scan(base,waveform,grid,dict(engines=["first","second"],intervals=votes),notes)
        revised=project(base,cases,grid["beats"],grid["downbeats"],dict(id="known-reference"))
        measured=evaluate(rows(truth),base["chords"],revised["chords"])
        reports.append(dict(name=name,metrics=measured,cases=cases,**totals))
        sf.write(out/f"{name}.wav",waveform,rate)
        (out/f"{name}.reference.lab").write_text("".join(f"{r['start']} {r['end']} {r['label']}\n" for r in rows(truth)))
        write(out/f"{name}.before.json",base)
        write(out/f"{name}.after.json",revised)
    write(out/"results.json",dict(scenes=reports,total={k:round(sum(r["metrics"][k] for r in reports),6)
                                                         for k in reports[0]["metrics"]}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    run(args.output)
