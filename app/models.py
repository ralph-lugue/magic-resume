"""SQLAlchemy models: User and Template."""
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    # is_admin: can manage users. is_allowed: may use the app (granted by an admin).
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_allowed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Cumulative count of templates generated; capped per user, reset by an admin.
    template_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # Per-user preferences.
    precheck_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    skills_in_heading: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Optional static text (e.g. an interview-prep prompt) the user configures
    # once in Settings; "Copy resume + JD" appends it verbatim. Blank = off.
    interview_prompt: Mapped[str] = mapped_column(Text, default="")
    # Downloaded-filename suffix: "" (plain "Name.pdf"), "title" ("Name_Job_
    # Title.pdf"), or "company" ("Name_Company.pdf") — lets multiple
    # applications' downloads be told apart. Superseded filename_add_company,
    # left in place unused rather than migrated.
    filename_add_company: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    filename_suffix: Mapped[str] = mapped_column(String(16), default="")
    # Per-user grant for the browser extension's API (app.routers.extension) —
    # granted individually by an admin, default off for everyone including admins.
    extension_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # The extension authenticates with this token (Authorization: Bearer …),
    # not the session cookie — a cross-site fetch() from a chrome-extension://
    # origin can't reliably carry a SameSite=Lax cookie, and loosening the
    # cookie's SameSite to None would weaken CSRF protection for the whole
    # app, not just this one feature. Blank until the user generates one in
    # Settings; regenerating invalidates the previous token.
    extension_token: Mapped[str] = mapped_column(String(64), default="", index=True)
    # Cumulative tokens + USD cost from this user's tailoring (persists even if a
    # résumé is later deleted — never decremented).
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cost: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    templates: Mapped[list["Template"]] = relationship(
        back_populates="owner", cascade="all, delete-orphan"
    )


class Template(Base):
    """A PDF resume template owned by a user.

    Each template carries its own Jinja HTML body and CSS so it can be edited
    and previewed independently. New templates are seeded from the built-in
    target-adhering layout (see app.default_layout).
    """

    __tablename__ = "templates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True, nullable=False)

    name: Mapped[str] = mapped_column(String(120), nullable=False)
    # Free-form note / general prompt guiding the template's intent.
    note: Mapped[str] = mapped_column(Text, default="")

    # The renderable layout: a Jinja HTML body and a CSS block.
    html: Mapped[str] = mapped_column(Text, nullable=False)
    css: Mapped[str] = mapped_column(Text, nullable=False)
    # AI model key that generated the layout ("" = built-in fallback / legacy).
    model: Mapped[str] = mapped_column(String(64), default="")
    # Selectable font theme key (see app.font_themes); "" keeps the template's CSS.
    font_theme: Mapped[str] = mapped_column(String(32), default="")

    # Token usage + USD cost to generate this template (0 for the fallback layout).
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cost: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )

    owner: Mapped["User"] = relationship(back_populates="templates")


class Profile(Base):
    """A reusable, structured snapshot of one person's real résumé.

    Built once (by classifying pasted résumé text with the cheap model), then
    selected on later tailorings instead of re-pasting the text — cheaper and
    consistent. `data` is the JSON profile dict: name, title, location, contact,
    summary, skills, experience[], education[]. `source_resume` keeps the raw
    text it was parsed from.
    """

    __tablename__ = "profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True, nullable=False)

    name: Mapped[str] = mapped_column(String(120), nullable=False)
    data: Mapped[str] = mapped_column(Text, nullable=False)  # JSON profile dict
    source_resume: Mapped[str] = mapped_column(Text, default="")
    # AI model key that extracted this profile ("" for legacy rows).
    model: Mapped[str] = mapped_column(String(64), default="")

    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cost: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )


class UsageEvent(Base):
    """A timestamped AI usage record for activities without their own row.

    Currently: answer drafting (kind='answers'). Gives period analytics
    visibility into spend that otherwise only lands in lifetime user totals.
    """

    __tablename__ = "usage_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), default="answers")
    model: Mapped[str] = mapped_column(String(64), default="")
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cost: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class Resume(Base):
    """A tailored résumé generated from a source résumé + a job description.

    `data` is the JSON-serialized resume dict (the same shape templates render —
    see app.sample_data). The original inputs are kept so a generation can be
    inspected or re-run. `template_id` points at the Template it renders into
    (a plain id, not an FK constraint — a missing/deleted template falls back to
    the built-in layout).
    """

    __tablename__ = "resumes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True, nullable=False)

    title: Mapped[str] = mapped_column(String(255), default="")
    template_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Which saved profile was the source (plain id, no FK; None = pasted text).
    profile_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    data: Mapped[str] = mapped_column(Text, nullable=False)  # JSON resume dict
    source_resume: Mapped[str] = mapped_column(Text, default="")
    jd: Mapped[str] = mapped_column(Text, default="")
    main_stack: Mapped[str] = mapped_column(Text, default="")
    # Optional free-form extra instructions the user typed for this tailoring.
    extra_instructions: Mapped[str] = mapped_column(Text, default="")
    # AI model key used for this tailoring ("" for legacy rows).
    model: Mapped[str] = mapped_column(String(64), default="")
    # Token usage + USD cost for this specific tailoring.
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cost: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)

    # Pulled from the JD during generation (empty if not stated).
    target_company: Mapped[str] = mapped_column(Text, default="")
    target_salary: Mapped[str] = mapped_column(Text, default="")
    # Wall-clock seconds the generation took.
    gen_seconds: Mapped[float] = mapped_column(Float, default=0.0)
    # Estimated ATS-readiness score (0-100) at generation time.
    ats_score: Mapped[float] = mapped_column(Float, default=0.0)

    # Generated cover letter text (plain paragraphs, blank-line separated).
    # Overwritten on regeneration — it's a sub-artifact of this one resume,
    # not a separate history entry.
    cover_letter: Mapped[str] = mapped_column(Text, default="")

    # Beta: one-page mode. Renders through the SAME template as any other
    # resume (template_id, or the built-in default) — one_page only adds a
    # font/spacing scale factor (see app.onepage.fit_one_page) resolved once
    # at generation time and re-applied to the live template on every render,
    # so editing the underlying template later still works normally.
    one_page: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    one_page_scale: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class Answer(Base):
    """A saved application-question answer, generated for one resume.

    Append-only log (not upserted) — asking the same question again for the
    same resume just adds another row, so the history stays a complete record
    of everything ever generated, browsable from that resume's page.
    """

    __tablename__ = "answers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    resume_id: Mapped[int] = mapped_column(ForeignKey("resumes.id"), index=True, nullable=False)
    question: Mapped[str] = mapped_column(Text, default="")
    answer: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
