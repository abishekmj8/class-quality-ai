"""Streamlit UI. Thin layer: collect input, run the pipeline, render the report.

Privacy: recordings live only in a per-request temp dir that is deleted before the
report renders; nothing is written to persistent storage.
"""

from __future__ import annotations

import hmac
import logging
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

import streamlit as st
from streamlit.runtime.uploaded_file_manager import UploadedFile

from classq import media
from classq.config import (
    PROVIDER_LABELS,
    ProviderName,
    Settings,
    UserOverrides,
    get_settings,
    with_user_keys,
)
from classq.fetch import FetchError, download
from classq.pipeline import assess_recording, default_audio_analyser
from classq.providers import build_judge
from classq.providers.base import ProviderError
from classq.rubric import CRITERIA
from classq.schemas import Assessment, QualityLabel, seconds_to_timestamp

logger = logging.getLogger(__name__)

MAX_THUMBNAILS = 14
VIDEO_TYPES = ["mp4", "mov", "mkv", "webm"]
LABEL_COLOURS: dict[QualityLabel, str] = {
    QualityLabel.EXCELLENT: "green",
    QualityLabel.GOOD: "blue",
    QualityLabel.AVERAGE: "orange",
    QualityLabel.POOR: "red",
}
CRITERION_TITLES = {c.id: c.title for c in CRITERIA}
CRITERION_WEIGHTS = {c.id: c.weight for c in CRITERIA}


@dataclass(frozen=True, slots=True)
class Report:
    assessment: Assessment
    thumbnails: dict[int, bytes]
    source_name: str


# Where to get a key, and how each provider sees the class.
KEY_HELP: dict[ProviderName, str] = {
    "gemini": "Free at https://aistudio.google.com/apikey. Watches the video itself (recommended).",
    "groq": "Free at https://console.groq.com/keys. Transcribes speech and samples frames.",
    "openai": "Paid; https://platform.openai.com/api-keys. Transcribes speech and samples frames.",
    "anthropic": "Paid; https://console.anthropic.com/settings/keys. Samples frames; "
    "needs the Zoom .vtt transcript.",
    "custom": "Any OpenAI-compatible API (Together, Mistral, OpenRouter...). Samples "
    "frames; needs the Zoom .vtt transcript.",
}


KEYED_PROVIDERS: tuple[ProviderName, ...] = ("gemini", "groq", "openai", "anthropic")


def _user_overrides() -> UserOverrides:
    # Keys live only in this browser session's widget state: never logged, stored or
    # sent anywhere except the chosen provider's API.
    keys: dict[ProviderName, str] = {}
    with st.sidebar:
        st.subheader("Your own API key (optional)")
        st.caption(
            "Use your own key instead of the app's. Kept only for this browser session "
            "and never stored or logged."
        )
        for name in KEYED_PROVIDERS:
            keys[name] = st.text_input(
                f"{PROVIDER_LABELS[name]} API key",
                type="password",
                help=KEY_HELP[name],
                key=f"key_{name}",
            )
        with st.expander("Custom OpenAI-compatible endpoint"):
            st.caption(KEY_HELP["custom"])
            base_url = st.text_input(
                "Base URL", placeholder="https://api.together.xyz/v1", key="custom_url"
            )
            model = st.text_input(
                "Model (must accept images)",
                placeholder="meta-llama/Llama-4-Scout-17B-16E-Instruct",
                key="custom_model",
            )
            keys["custom"] = st.text_input("API key", type="password", key="key_custom")
    return UserOverrides(api_keys=keys, custom_base_url=base_url, custom_model=model)


def _needs_transcript(provider: ProviderName, settings: Settings) -> bool:
    return provider == "anthropic" or (provider == "custom" and not settings.custom_asr_model)


def _check_access(settings: Settings, *, prompt: bool) -> bool:
    """True when the visitor may use the server's own API keys."""
    if settings.access_code is None:
        return True
    if st.session_state.get("access_ok"):
        return True
    if not prompt:
        return False
    code = st.text_input("Access code", type="password")
    if code and hmac.compare_digest(code, settings.access_code.get_secret_value()):
        st.session_state["access_ok"] = True
        st.rerun()
    elif code:
        st.error("Incorrect access code.")
    return False


def _thumbnails(video: Path, assessment: Assessment) -> dict[int, bytes]:
    seconds = sorted({e.seconds for c in assessment.judge.criteria for e in c.evidence})
    thumbs: dict[int, bytes] = {}
    for at in seconds[:MAX_THUMBNAILS]:
        if at > assessment.facts.duration_sec:
            continue  # model cited a timestamp past the end; don't render a bogus frame
        try:
            thumbs[at] = media.extract_frame_jpeg(video, at, width=480)
        except media.MediaError:
            logger.warning("Thumbnail extraction failed at %ss", at)
    return thumbs


def _run(
    settings: Settings,
    provider: ProviderName,
    upload: UploadedFile | None,
    link: str,
    vtt: UploadedFile | None,
) -> Report | None:
    workdir = Path(tempfile.mkdtemp(prefix="classq-"))
    try:
        with st.status("Assessing class…", expanded=True) as status:
            if upload is not None:
                video = workdir / f"input{Path(upload.name).suffix.lower()}"
                video.write_bytes(upload.getbuffer())
                source_name = upload.name
            else:
                status.write("Downloading recording…")
                video = download(
                    link, workdir / "input.mp4", max_bytes=settings.max_upload_mb * 2**20
                )
                source_name = link
            vtt_text = vtt.getvalue().decode("utf-8", errors="replace") if vtt else None

            assessment = assess_recording(
                video_path=video,
                vtt_text=vtt_text,
                judge=build_judge(provider, settings),
                workdir=workdir,
                analyse_audio=default_audio_analyser(settings),
                progress=status.write,
            )
            status.write("Extracting evidence frames…")
            thumbs = _thumbnails(video, assessment)
            status.update(label="Assessment complete", state="complete", expanded=False)
        return Report(assessment, thumbs, source_name)
    except (FetchError, ProviderError, media.MediaError) as exc:
        st.error(str(exc))
        return None
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _render_visual(a: Assessment) -> None:
    v = a.judge.visual_setup
    cols = st.columns(6)
    cols[0].metric("8x8 background", v.branded_background)
    cols[1].metric("Tutor face visible", v.tutor_face_visible)
    cols[2].metric("Camera off", f"~{v.camera_off_minutes:.0f} min")
    cols[3].metric("Lighting", v.lighting)
    cols[4].metric("Tutor A/V issues", v.tutor_av_issues)
    cols[5].metric(
        "Student A/V issues",
        v.student_av_issues,
        help="Children's device problems; shown for context, not held against the tutor.",
    )
    if v.notes:
        st.caption(v.notes)


def _render_facts(a: Assessment) -> None:
    f = a.facts
    st.write(
        f"**Duration:** {seconds_to_timestamp(f.duration_sec)} · "
        f"**class starts** ~{seconds_to_timestamp(f.class_start_sec)}"
    )
    if f.silences:
        listed = ", ".join(
            f"{seconds_to_timestamp(s.start)} ({s.duration:.0f}s)" for s in f.long_silences[:8]
        )
        st.write(f"**In-class dead air:** {len(f.silences)} — longest: {listed}")
    else:
        st.write("**In-class dead air:** none detected")
    if (m := f.transcript) is not None:
        st.write(
            f"**Transcript:** {m.student_count} students spoke · tutor talk share "
            f"{m.tutor_talk_share:.0%} · {m.turns_per_minute} turns/min · "
            f"{m.student_turns_first_10_min} student turns in first 10 min"
        )
        if m.quiet_students:
            st.write(f"**Spoke far less than peers:** {', '.join(m.quiet_students)}")
        st.bar_chart(m.student_turns, horizontal=True, x_label="turns")


def _render(report: Report) -> None:
    a = report.assessment
    colour = LABEL_COLOURS[a.label]
    st.markdown(f"## :{colour}-background[ {a.label.value} ]  ·  score {a.weighted_score:.0f}/100")
    st.caption(f"{report.source_name} · assessed by {a.provider} ({a.model})")
    for cap in a.caps_applied:
        st.warning(f"Setup rule: {cap} (score alone suggested {a.uncapped_label.value}).")

    st.write(a.judge.summary)
    left, right = st.columns(2)
    with left:
        st.markdown("**Strengths**")
        for item in a.judge.strengths:
            st.markdown(f"- {item}")
    with right:
        st.markdown("**To improve**")
        for item in a.judge.improvements:
            st.markdown(f"- {item}")

    st.subheader("Visual & AV setup")
    _render_visual(a)

    st.subheader("Criteria")
    for c in a.judge.criteria:
        weight = CRITERION_WEIGHTS[c.criterion]
        title = f"{CRITERION_TITLES[c.criterion]} — {c.score}/5 (weight {weight}%)"
        with st.expander(title, expanded=c.score <= 2):
            st.write(c.rationale)
            for e in c.evidence:
                cols = st.columns([1, 3])
                if thumb := report.thumbnails.get(e.seconds):
                    cols[0].image(thumb, caption=e.timestamp)
                else:
                    cols[0].markdown(f"`{e.timestamp}`")
                quote = f'\n\n> "{e.quote}"' if e.quote else ""
                cols[1].markdown(f"{e.observation}{quote}")
            st.info(f"Suggestion: {c.improvement}")

    with st.expander("Measured signals (computed locally, no AI)"):
        _render_facts(a)

    st.download_button(
        "Download report (JSON)",
        a.model_dump_json(indent=2),
        file_name="class-assessment.json",
        mime="application/json",
    )


def main() -> None:
    st.set_page_config(page_title="Class Quality Assessor", page_icon="♟️", layout="wide")
    st.title("♟️ Class Quality Assessor")
    st.caption(
        "Upload an 8x8 class recording to get a Poor / Average / Good / Excellent rating "
        "with timestamped evidence. Recordings are processed in memory and deleted after "
        "the assessment."
    )
    base_settings = get_settings()
    overrides = _user_overrides()
    own_keys = overrides.providers_with_keys
    # A visitor bringing their own key doesn't need the access code: it only guards
    # the server's keys, which with_user_keys withholds from them.
    server_access = _check_access(base_settings, prompt=not own_keys)
    if not server_access and not own_keys:
        st.info("No access code? Add your own API key in the sidebar.")
        return
    settings = with_user_keys(base_settings, overrides, allow_server_keys=server_access)
    providers = settings.available_providers()
    if not providers:
        st.error(
            "No AI provider is ready. Add an API key in the sidebar (a custom endpoint "
            "also needs its base URL and model)."
        )
        return
    if own_keys:
        st.caption(
            "Using the API key you provided for: "
            + ", ".join(PROVIDER_LABELS[name] for name in own_keys)
        )

    with st.form("input"):
        upload_tab, link_tab = st.tabs(["Upload recording", "Link"])
        with upload_tab:
            upload = st.file_uploader("Class recording", type=VIDEO_TYPES)
        with link_tab:
            link = st.text_input("Direct download or public Google Drive link")
        vtt = st.file_uploader(
            "Zoom transcript (.vtt, optional — improves speaker attribution)", type=["vtt"]
        )
        default_index = (
            providers.index(settings.default_provider)
            if settings.default_provider in providers
            else 0
        )
        provider = st.radio(
            "AI provider",
            providers,
            index=default_index,
            horizontal=True,
            format_func=PROVIDER_LABELS.__getitem__,
            help="Gemini watches the video itself. The others read the transcript and "
            "inspect sampled frames; Anthropic and custom endpoints need the .vtt.",
        )
        submitted = st.form_submit_button("Assess class", type="primary")

    if submitted:
        if upload is None and not link.strip():
            st.warning("Upload a recording or paste a link.")
        elif vtt is None and _needs_transcript(provider, settings):
            st.warning(
                f"{PROVIDER_LABELS[provider]} can't transcribe speech here; upload the "
                "Zoom .vtt transcript too, or pick another provider."
            )
        else:
            st.session_state["report"] = _run(settings, provider, upload, link, vtt)

    if (report := st.session_state.get("report")) is not None:
        _render(report)


main()
