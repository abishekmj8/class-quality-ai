# AI interaction logs

[`session-transcript.md`](session-transcript.md) is the full build conversation with
Claude Code (Claude Opus 5.5). It includes every prompt, every reply, the approved plan,
and a one-line summary of each tool call.

## How AI was used

- **Planning:** the AI read the brief and the reviewer notes (`feedbacks.pdf`), profiled
  the sample transcripts, and proposed the plan: multimodal judge, rubric drawn from the
  reviewer notes, label computed in code. The plan was approved before any code was written.
- **Building:** the AI wrote the code and the 77 tests, then ran the evaluation against
  the 10 labelled classes after each change.
- **Debugging:**
  - **`gemini-2.5-flash` retired:** switched models.
  - **`gemini-3.8-flash` never answered:** measured it, then added a per-model timeout
    and fallback.
  - **Full-fps video too slow:** cut the frame rate to 0.2 fps, halving the tokens.
- **Rubric corrections from reading the reports:**
  - **Student echo blamed on the tutor:** a student's echoing device tripped the tutor
    A/V cap, so A/V issues are now attributed separately to tutor and students.
  - **Penalties too soft:** setup defects only capped the label at Average; they now
    cap it at Poor, matching the reviewer's tiers.
  - **Overfitting check:** thresholds are validated with leave-one-out, so each class is
    scored with cut-offs tuned without it.
- **Security:**
  - **Leaked key:** GitHub push protection caught an API key accidentally pasted into
    `.env.example`. It was removed from the history before the push, and the exposed key
    was flagged for rotation.
  - **Protecting the owner's quota:** an access code protects it. A visitor using their
    own key never gets the server's keys. A visitor-entered endpoint must be a public
    `https://` address and is never sent the server's key.

## Redaction

- **Left out:** tool outputs and file contents, because they contain class transcripts
  and evaluation dumps.
- **Replaced with `[name]`:** every speaker name found in the class transcripts
  (children and tutors).
- **Also replaced:** emails, API keys and local usernames.
- **Not included:** reasoning that was hidden during the session.

The recordings, transcripts and reviewer notes are never committed to the repo.
