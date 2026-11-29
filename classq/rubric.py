"""Assessment rubric and prompt construction.

Criteria, weights and tier anchors are distilled from the organiser's reviewer notes on
the labelled sample classes (feedbacks.pdf). Anchors are paraphrased and anonymised:
no tutor names or recording content are embedded in the prompt.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType

from classq.schemas import CriterionId, LocalFacts, VisualSetup, seconds_to_timestamp


@dataclass(frozen=True, slots=True)
class Criterion:
    id: CriterionId
    title: str
    weight: int
    look_for: str


CRITERIA: tuple[Criterion, ...] = (
    Criterion(
        CriterionId.OPENING,
        "Opening & rapport",
        15,
        "Warm greeting of each child as they join, small talk/warm-up before teaching, "
        "giving NEW joiners time to introduce themselves, a clear agenda. Jumping straight "
        "into revision or puzzles with no rapport is a strong negative. A polite 'hello' "
        "followed immediately by content is NOT rapport: score at most 2 if there is no "
        "warm-up conversation, and at most 2 if a new or unfamiliar child is never invited "
        "to introduce themselves.",
    ),
    Criterion(
        CriterionId.ENGAGEMENT,
        "Individual engagement",
        25,
        "Calls on each child BY NAME, asks individual questions, makes sure every child "
        "participates (not just the most vocal), checks understanding, reacts to answers. "
        "Count which children were never addressed.",
    ),
    Criterion(
        CriterionId.ENERGY,
        "Energy & warmth",
        20,
        "Energetic, pleasant, happy tone suitable for children; specific praise and "
        "encouragement; patience with wrong answers; laughter/fun. Flat, low-energy or "
        "purely transactional delivery is a negative even if content is correct. Polite but "
        "calm/routine delivery with stock praise ('good', 'well played') is a 2, not a 3; "
        "reserve 4-5 for audibly enthusiastic, playful tutors who visibly energise children.",
    ),
    Criterion(
        CriterionId.CLARITY,
        "Teaching clarity & structure",
        15,
        "Clear explanations of chess concepts, recap linked to new content, well-paced "
        "puzzles, use of board/screen share or topic videos, little dead air or confusion.",
    ),
    Criterion(
        CriterionId.CLOSURE,
        "Closure & homework",
        10,
        "Summarises the lesson, assigns homework/practice, previews next class, warm "
        "goodbye. An abrupt end or no homework is a negative.",
    ),
    Criterion(
        CriterionId.SETUP,
        "Visual & AV setup",
        15,
        "Tutor camera ON with face clearly visible throughout, official 8x8 branded "
        "virtual background, adequate lighting, clear audio/video FROM THE TUTOR. Camera "
        "off, face not visible, no branded background, dark room or repeated problems with "
        "the tutor's own mic/connection are significant negatives. Judge only the time the "
        "class is in session (ignore waiting before students arrive). Student-side echo or "
        "disconnects are not the tutor's fault; credit or fault only how the tutor handles them.",
    ),
)

WEIGHTS: MappingProxyType[CriterionId, int] = MappingProxyType({c.id: c.weight for c in CRITERIA})
assert sum(WEIGHTS.values()) == 100, "criterion weights must sum to 100"

TIER_ANCHORS = """\
Reference tiers from the organiser's own reviews of sample classes:
- Excellent: strong rapport; considers everyone; calls each child individually with \
questions; branded background on; homework shared (or topic videos used).
- Good: good introduction and branded background; individually asks everyone; but \
interaction could be more pleasant OR homework missing.
- Average: background on and individual questions asked, BUT low energy / not pleasant \
enough, poor lighting or clarity issues, homework missing.
- Weak (map to Poor): goes straight into revision without rapport; no time for new \
joiners to introduce themselves; weak intro and conclusion; low energy; tutor camera \
sometimes off.
- Known quality issue (map to Poor): no branded background, or tutor's face not visible, \
plus little rapport and an unhappy/flat tone."""

MISLEADING_SIGNALS = """\
Signals that look meaningful but are NOT on their own:
- Counting the word "homework": one mention at the end can be enough; many mentions can \
still be an average class.
- Tutor talk share: good tutors may talk a lot (beginners) or little (puzzle-solving).
- Number of praise words: judge sincerity and specificity, not volume.
- Transcript speaker labels may be wrong (e.g. screen-share audio labelled separately; \
children on a parent's device). Use the audio and video to verify.
- Children's audio/camera problems are NOT the tutor's fault; judge how the tutor handles them."""


def _format_facts(facts: LocalFacts) -> str:
    lines = [
        f"- Recording duration: {seconds_to_timestamp(facts.duration_sec)}",
        f"- Class starts (first speech) at ~{seconds_to_timestamp(facts.class_start_sec)}; "
        "anything earlier is pre-class waiting and must not be penalised.",
    ]
    silences = facts.long_silences
    if silences:
        total = sum(s.duration for s in silences)
        top = ", ".join(
            f"{seconds_to_timestamp(s.start)} ({s.duration:.0f}s)" for s in silences[:6]
        )
        lines.append(
            f"- In-class dead-air stretches detected from audio: {len(silences)}, "
            f"total {total:.0f}s; "
            f"longest at {top}"
        )
    else:
        lines.append("- Dead-air stretches detected from audio: none")
    if (m := facts.transcript) is not None:
        lines += [
            f"- Tutor (by most words spoken): {m.tutor}",
            f"- Students who spoke: {m.student_count}; turns per student: {m.student_turns}",
            f"- Students who spoke far less than peers (possibly left out — check whether "
            f"the tutor invited them, and whether a name is really a parent's device): "
            f"{m.quiet_students or 'none'}",
            f"- Tutor share of talk time: {m.tutor_talk_share:.0%}; "
            f"turns per minute: {m.turns_per_minute}",
            f"- Student turns in first 10 minutes: {m.student_turns_first_10_min}",
        ]
    return "\n".join(lines)


def _format_criteria() -> str:
    return "\n".join(
        f"- `{c.id.value}` — {c.title} (weight {c.weight}%): {c.look_for}" for c in CRITERIA
    )


SYSTEM_PROMPT = """\
You are an experienced academic quality reviewer for 8x8, an online chess academy for \
children. You review recorded Zoom classes and give tutors specific, evidence-based \
feedback. You are fair, concrete and never generic: every claim cites a timestamp and, \
where possible, a short quote or a description of what is visible on screen."""

_SCORING_GUIDE = """\
Score every criterion 1-5: 1 = clearly poor / absent, 2 = weak, 3 = acceptable, \
4 = good, 5 = exemplary. Do not output an overall label; it is computed from your scores.
Rules:
- Give 1-4 evidence items per criterion with timestamps (HH:MM:SS from the start of the \
recording). Quotes must be short and verbatim; use null if no quote applies.
- Prefer observations a reviewer could verify by jumping to the timestamp.
- `improvement` must be one actionable suggestion specific to this tutor.
- Refer to children by first name only, or as "a student"."""


def build_video_prompt(facts: LocalFacts, transcript_text: str | None) -> str:
    """Prompt for a judge that watches and listens to the recording itself."""
    parts = [
        "Assess the attached class recording (video and audio).",
        "## Criteria\n" + _format_criteria(),
        "## Calibration\n" + TIER_ANCHORS,
        "## Caution\n" + MISLEADING_SIGNALS,
        "## Measured facts (computed locally, reliable)\n" + _format_facts(facts),
        "## Visual setup\nAlso fill `visual_setup` from what you SEE and HEAR, counting only "
        f"time after the class starts (~{seconds_to_timestamp(facts.class_start_sec)}): "
        "whether the official 8x8 branded background is present, how often the tutor's "
        "face is visible, approximate minutes the tutor's camera is off during the class, "
        "lighting quality. Split audio/video problems by source: `tutor_av_issues` covers "
        "ONLY the tutor's own mic, camera, connection or screen share; `student_av_issues` "
        "covers children's devices (echo from a second device, poor mic, disconnects). "
        "Name the source of each problem in `notes`.",
        "## Output\n" + _SCORING_GUIDE,
    ]
    if transcript_text:
        parts.insert(
            5,
            "## Zoom transcript (speaker-labelled; may be partial or mislabelled)\n"
            + transcript_text,
        )
    return "\n\n".join(parts)


def build_text_judge_prompt(
    facts: LocalFacts, transcript_text: str, visual: VisualSetup, schema_json: str
) -> str:
    """Prompt for a judge that only sees the transcript plus a frame-based visual summary."""
    return "\n\n".join(
        [
            "Assess this class from its transcript, the measured facts and the visual "
            "summary derived from sampled video frames. You cannot hear tone directly: "
            "infer energy and warmth from wording, praise, pacing and the children's "
            "responses, and say so in your rationale.",
            "## Criteria\n" + _format_criteria(),
            "## Calibration\n" + TIER_ANCHORS,
            "## Caution\n" + MISLEADING_SIGNALS,
            "## Measured facts (computed locally, reliable)\n" + _format_facts(facts),
            "## Visual summary from sampled frames\n" + visual.model_dump_json(indent=2),
            "## Transcript\n" + transcript_text,
            "## Output\n" + _SCORING_GUIDE + "\nFor `visual_av_setup`, base evidence on the "
            "visual summary and any audio complaints in the transcript.\nRespond with ONLY "
            "a JSON object matching this JSON schema:\n" + schema_json,
        ]
    )


FRAME_PROMPT = """\
These are frames sampled from a recorded Zoom chess class for children, in order. \
The labels give each frame's index and timestamp. For EACH frame, report what you see \
about the TUTOR (the adult teacher, usually presenting or in a speaker tile; a shared \
chessboard screen may also be visible).
Respond with ONLY JSON: {"frames": [{"index": int, "tutor_tile_visible": bool, \
"tutor_camera_on": bool, "tutor_face_visible": bool, "branded_background": \
"present"|"absent"|"unclear", "lighting": "good"|"dim"|"poor", "note": str}]}.
"branded_background" means an official 8x8 logo/branded virtual background behind the tutor."""
