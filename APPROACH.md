# Approach

**Approach.** Profiling the sample transcripts showed that no single metric separated
the tiers. Talk share, homework mentions and praise counts all overlapped. The reviewer
notes showed that several decisive signals are *visual*: the 8x8 background, whether
the tutor's face is visible, and whether the camera is on. So Gemini watches a
compressed copy of the class (0.2 fps plus audio) and scores six criteria derived from
those notes. Every score must cite timestamped evidence, and thumbnails let a reviewer
check it. **The code computes the label, not the model**, using weighted scores plus
hard caps for setup defects. Locally measured facts (in-class dead air, turns per
student) ground the model's claims. A Groq fallback (Whisper, frame vision, text judge)
sits behind the same interface.

**Results (10 labelled classes).** 9/10 exact, 10/10 within one tier. That is
in-sample: estimating with leave-one-out, so the cut-offs are never tuned on the class
being scored, gives **5/10 exact, 10/10 within one tier**. Poor and Excellent are
reliable. The miss is Good vs Average (B516, Average, scored above a Good class). The
reviewer's distinction there ("more pleasant interaction", lighting) is subtle.

**What failed and changed.** `gemini-2.5-flash` was retired; `gemini-3.8-flash` didn't
respond, even to trivial prompts. Full-fps video (245k tokens) never returned, while
0.2 fps (116k) returns in about 20 s. A student's echoing device tripped the tutor A/V
cap, so A/V is now split by source. Setup caps at Average under-penalised; the
reviewer's tiers put those defects at Poor. The homework keyword is misleading: the
class with the most mentions is Average.

**Limitations.** n=10, so the cut-offs are calibrated, not learned. Without a .vtt,
speaker attribution is weaker. The free Gemini tier may retain inputs, which needs
organiser approval for recordings of children.
