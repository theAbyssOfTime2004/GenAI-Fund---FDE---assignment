"""Persistent campaigns, evidence, drafts and outreach decisions."""
from datetime import datetime, timezone

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow():
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Campaign(Base):
    __tablename__ = 'campaigns'
    __table_args__ = (CheckConstraint("source_type IN ('topic', 'seeds')", name='campaign_source_type'),)
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    segment: Mapped[str] = mapped_column(Text)
    source_type: Mapped[str] = mapped_column(String(20))
    source_value: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    is_controlled_test: Mapped[bool] = mapped_column(Boolean, default=False)
    test_recipient_id: Mapped[str | None] = mapped_column(String(30), nullable=True)
    test_attestation: Mapped[str] = mapped_column(Text, default='')
    # Archived campaigns keep all history but are hidden from the dashboard and read-only until restored.
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # What the campaign wants from these people, and the closing line added to every message.
    goal: Mapped[str] = mapped_column(Text, default='')
    call_to_action: Mapped[str] = mapped_column(Text, default='')
    # Topic search: X's next page token, valid only for the query it was issued for.
    discovery_cursor: Mapped[str | None] = mapped_column(Text, nullable=True)
    discovery_cursor_query: Mapped[str] = mapped_column(Text, default='')
    # Hosted mode: the app user who owns this campaign; only they can see or use it.
    # Local mode (no logins) leaves it empty.
    user_id: Mapped[int | None] = mapped_column(ForeignKey('users.id'), nullable=True, index=True)


class User(Base):
    """App login for hosted mode. Passwords are stored as scrypt hashes only."""
    __tablename__ = 'users'
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(60), unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=True)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Candidate(Base):
    __tablename__ = 'candidates'
    id: Mapped[str] = mapped_column(String(30), primary_key=True)  # X user ID
    username: Mapped[str] = mapped_column(String(30))
    name: Mapped[str] = mapped_column(String(200))
    bio: Mapped[str] = mapped_column(Text, default='')
    location: Mapped[str] = mapped_column(String(200), default='')  # free text from the X profile
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CampaignCandidate(Base):
    __tablename__ = 'campaign_candidates'
    __table_args__ = (CheckConstraint("review_state IN ('unreviewed', 'shortlisted', 'dismissed')", name='candidate_review_state'),)
    campaign_id: Mapped[int] = mapped_column(ForeignKey('campaigns.id'), primary_key=True)
    candidate_id: Mapped[str] = mapped_column(ForeignKey('candidates.id'), primary_key=True)
    assessment: Mapped[str] = mapped_column(String(40))
    reason: Mapped[str] = mapped_column(Text)
    # AI judgment of the X profile location against a place named in the campaign audience:
    # in_region, outside_region, unknown or not_applicable (None: not judged yet).
    location_fit: Mapped[str | None] = mapped_column(String(20), nullable=True)
    review_state: Mapped[str] = mapped_column(String(20), default='unreviewed')
    candidate: Mapped[Candidate] = relationship()


class Evidence(Base):
    __tablename__ = 'evidence'
    __table_args__ = (UniqueConstraint('campaign_id', 'candidate_id', 'post_id', name='uq_campaign_post'),)
    id: Mapped[int] = mapped_column(primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey('campaigns.id'))
    candidate_id: Mapped[str] = mapped_column(ForeignKey('candidates.id'))
    post_id: Mapped[str] = mapped_column(String(30))
    text: Mapped[str] = mapped_column(Text)
    posted_at: Mapped[str] = mapped_column(String(40), default='')
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    @property
    def url(self):
        return f'https://x.com/i/status/{self.post_id}'


class DiscoveryRun(Base):
    __tablename__ = 'discovery_runs'
    __table_args__ = (Index('uq_running_discovery', 'campaign_id', unique=True, sqlite_where=text("status = 'running'")),)
    id: Mapped[int] = mapped_column(primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey('campaigns.id'))
    status: Mapped[str] = mapped_column(String(20))
    summary: Mapped[str] = mapped_column(Text, default='')
    resources_read: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Draft(Base):
    __tablename__ = 'drafts'
    __table_args__ = (
        ForeignKeyConstraint(['campaign_id', 'candidate_id'],
                             ['campaign_candidates.campaign_id', 'campaign_candidates.candidate_id']),
        UniqueConstraint('campaign_id', 'candidate_id', 'revision', name='uq_draft_revision'),
        CheckConstraint("status IN ('draft', 'approved', 'rejected', 'superseded')", name='draft_status'),
        Index('uq_current_draft', 'campaign_id', 'candidate_id', unique=True,
              sqlite_where=text("status != 'superseded'")),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    campaign_id: Mapped[int] = mapped_column(Integer)
    candidate_id: Mapped[str] = mapped_column(String(30))
    revision: Mapped[int] = mapped_column(Integer)
    body: Mapped[str] = mapped_column(Text)
    evidence_snapshot: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default='draft')
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class GenerationRun(Base):
    __tablename__ = 'generation_runs'
    __table_args__ = (
        ForeignKeyConstraint(['campaign_id', 'candidate_id'],
                             ['campaign_candidates.campaign_id', 'campaign_candidates.candidate_id']),
        Index('uq_running_generation', 'campaign_id', 'candidate_id', unique=True,
              sqlite_where=text("status = 'running'")),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    campaign_id: Mapped[int] = mapped_column(Integer)
    candidate_id: Mapped[str] = mapped_column(String(30))
    status: Mapped[str] = mapped_column(String(20))
    model: Mapped[str] = mapped_column(String(200))
    summary: Mapped[str] = mapped_column(Text, default='')
    input_snapshot: Mapped[str] = mapped_column(Text)
    result_snapshot: Mapped[str] = mapped_column(Text, default='')
    draft_id: Mapped[int | None] = mapped_column(ForeignKey('drafts.id'), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ContactPermission(Base):
    __tablename__ = 'contact_permissions'
    __table_args__ = (CheckConstraint("status IN ('unknown', 'consented', 'first_outreach', 'opted_out', 'already_contacted')", name='permission_status'),)
    sender_id: Mapped[str] = mapped_column(String(30), primary_key=True)
    recipient_id: Mapped[str] = mapped_column(ForeignKey('candidates.id'), primary_key=True)
    status: Mapped[str] = mapped_column(String(30), default='unknown')
    evidence: Mapped[str] = mapped_column(Text, default='')
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PermissionEvent(Base):
    __tablename__ = 'permission_events'
    id: Mapped[int] = mapped_column(primary_key=True)
    sender_id: Mapped[str] = mapped_column(String(30))
    recipient_id: Mapped[str] = mapped_column(ForeignKey('candidates.id'))
    status: Mapped[str] = mapped_column(String(30))
    evidence: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SendAttempt(Base):
    __tablename__ = 'send_attempts'
    __table_args__ = (
        UniqueConstraint('sender_id', 'recipient_id', name='uq_outreach_recipient'),
        CheckConstraint("status IN ('unknown', 'accepted', 'blocked')", name='send_status'),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    sender_id: Mapped[str] = mapped_column(String(30))
    recipient_id: Mapped[str] = mapped_column(ForeignKey('candidates.id'))
    draft_id: Mapped[int] = mapped_column(ForeignKey('drafts.id'))
    body: Mapped[str] = mapped_column(Text)
    payload: Mapped[str] = mapped_column(Text)
    message_id: Mapped[str] = mapped_column(String(100))
    permission_snapshot: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default='unknown')
    summary: Mapped[str] = mapped_column(Text, default='')
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    is_controlled_test: Mapped[bool] = mapped_column(Boolean, default=False)


class SendResolution(Base):
    __tablename__ = 'send_resolutions'
    id: Mapped[int] = mapped_column(primary_key=True)
    attempt_id: Mapped[int] = mapped_column(ForeignKey('send_attempts.id'), unique=True)
    evidence: Mapped[str] = mapped_column(Text)
    original_summary: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ControlledTestSend(Base):
    __tablename__ = 'controlled_test_sends'
    __table_args__ = (
        UniqueConstraint('sender_id', 'recipient_id', 'draft_id', name='uq_test_revision'),
        UniqueConstraint('sender_id', 'recipient_id', 'body_digest', name='uq_test_body'),
        CheckConstraint("status IN ('unknown', 'accepted', 'blocked')", name='controlled_send_status'),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    sender_id: Mapped[str] = mapped_column(String(30))
    recipient_id: Mapped[str] = mapped_column(ForeignKey('candidates.id'))
    campaign_id: Mapped[int] = mapped_column(ForeignKey('campaigns.id'))
    draft_id: Mapped[int] = mapped_column(ForeignKey('drafts.id'))
    body: Mapped[str] = mapped_column(Text)
    body_digest: Mapped[str] = mapped_column(String(64))
    payload: Mapped[str] = mapped_column(Text)
    message_id: Mapped[str] = mapped_column(String(100))
    permission_snapshot: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default='unknown')
    summary: Mapped[str] = mapped_column(Text, default='')
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Conversation(Base):
    __tablename__ = 'conversations'
    sender_id: Mapped[str] = mapped_column(String(30), primary_key=True)
    recipient_id: Mapped[str] = mapped_column(ForeignKey('candidates.id'), primary_key=True)
    next_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    seen_tokens: Mapped[str] = mapped_column(Text, default='[]')
    sync_status: Mapped[str] = mapped_column(String(30), default='never')
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ChatEvent(Base):
    __tablename__ = 'chat_events'
    __table_args__ = (ForeignKeyConstraint(['sender_id', 'recipient_id'],
                         ['conversations.sender_id', 'conversations.recipient_id']),)
    sender_id: Mapped[str] = mapped_column(String(30), primary_key=True)
    recipient_id: Mapped[str] = mapped_column(String(30), primary_key=True)
    event_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    api_authenticated: Mapped[bool] = mapped_column(Boolean, default=False)
    event_type: Mapped[str] = mapped_column(String(60))
    author_id: Mapped[str] = mapped_column(String(30), default='')
    message_id: Mapped[str] = mapped_column(String(100), default='')
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    body: Mapped[str] = mapped_column(Text, default='')
    occurred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SyncRun(Base):
    __tablename__ = 'sync_runs'
    __table_args__ = (
        ForeignKeyConstraint(['sender_id', 'recipient_id'],
                             ['conversations.sender_id', 'conversations.recipient_id']),
        Index('uq_running_sync', 'sender_id', 'recipient_id', unique=True,
              sqlite_where=text("status = 'running'")),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    sender_id: Mapped[str] = mapped_column(String(30))
    recipient_id: Mapped[str] = mapped_column(String(30))
    mode: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(30))
    pages_read: Mapped[int] = mapped_column(Integer, default=0)
    events_added: Mapped[int] = mapped_column(Integer, default=0)
    summary: Mapped[str] = mapped_column(Text, default='')
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ConversationSetup(Base):
    __tablename__ = 'conversation_setups'
    __table_args__ = (
        UniqueConstraint('sender_id', 'recipient_id', name='uq_conversation_setup'),
        CheckConstraint("status IN ('prepared', 'unknown', 'accepted', 'blocked')", name='setup_status'),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    sender_id: Mapped[str] = mapped_column(String(30))
    recipient_id: Mapped[str] = mapped_column(ForeignKey('candidates.id'))
    attempt_id: Mapped[int] = mapped_column(ForeignKey('send_attempts.id'), unique=True)
    status: Mapped[str] = mapped_column(String(20))
    payload: Mapped[str] = mapped_column(Text)  # Wrapped keys and signatures only.
    conversation_id: Mapped[str] = mapped_column(String(100))
    sequence_id: Mapped[str] = mapped_column(String(100), default='')
    summary: Mapped[str] = mapped_column(Text, default='')
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

