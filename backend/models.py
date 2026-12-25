"""
Database Models for Regulation Alert System - Enhanced for Big Data Analysis
- Bill: Stores bill metadata
- BillContent: Stores full bill text and structured data
- User: User accounts and authentication
- UserFavorite: User bookmarked bills
- UserReadingHistory: Track reading behavior (Big Data analytics)
- BillVersion: Historical bill versions (trend analysis)
- BillSummary: AI-generated summaries
- SearchHistory: Search analytics (aggregated after 90 days)
- SearchAnalytics: Long-term aggregated search data
"""
from datetime import datetime
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash

db = SQLAlchemy()


class Bill(db.Model):
    """Bill metadata - lightweight for fast search"""
    __tablename__ = 'bills'
    
    id = db.Column(db.Integer, primary_key=True)
    bill_id = db.Column(db.String(200), unique=True, nullable=False, index=True)
    title = db.Column(db.String(500), nullable=False, index=True)
    ministry = db.Column(db.String(200), index=True)
    status = db.Column(db.String(100))
    url = db.Column(db.String(500), nullable=False)
    introduction_date = db.Column(db.DateTime, nullable=True)

    # Official parliamentary source metadata (Phase 5)
    bill_number = db.Column(db.String(50), index=True)
    bill_year = db.Column(db.Integer, index=True)
    house = db.Column(db.String(50), index=True)
    bill_category = db.Column(db.String(100))
    bill_type = db.Column(db.String(50))
    introduced_by = db.Column(db.String(200))
    assented_date = db.Column(db.DateTime, nullable=True)
    act_number = db.Column(db.String(50))
    source_name = db.Column(db.String(100))
    official_source_url = db.Column(db.String(500))
    official_status = db.Column(db.String(100))
    prs_status = db.Column(db.String(100))
    
    # Timestamps
    date_scraped = db.Column(db.DateTime, default=datetime.utcnow)
    last_updated = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Relationship to content
    content = db.relationship('BillContent', backref='bill', uselist=False, cascade='all, delete-orphan')
    
    # Relationship to summary
    summary = db.relationship('BillSummary', backref='bill', uselist=False, cascade='all, delete-orphan')

    # Relationship to historical versions
    versions = db.relationship('BillVersion', backref='bill', lazy='dynamic', order_by='BillVersion.version_number', cascade='all, delete-orphan')
    
    def __repr__(self):
        return f'<Bill {self.bill_id}: {self.title[:50]}>'
    
    def to_dict(self):
        """Convert to dictionary for API responses"""
        return {
            'id': self.id,
            'bill_id': self.bill_id,
            'title': self.title,
            'ministry': self.ministry,
            'status': self.status,
            'url': self.url,
            'introduction_date': self.introduction_date.isoformat() if self.introduction_date else None,
            'bill_number': self.bill_number,
            'bill_year': self.bill_year,
            'house': self.house,
            'bill_category': self.bill_category,
            'bill_type': self.bill_type,
            'introduced_by': self.introduced_by,
            'assented_date': self.assented_date.isoformat() if self.assented_date else None,
            'act_number': self.act_number,
            'source_name': self.source_name,
            'official_source_url': self.official_source_url,
            'official_status': self.official_status,
            'prs_status': self.prs_status,
            'date_scraped': self.date_scraped.isoformat() if self.date_scraped else None,
            'last_updated': self.last_updated.isoformat() if self.last_updated else None
        }


class BillContent(db.Model):
    """Bill full content - fetched on-demand"""
    __tablename__ = 'bill_contents'
    
    id = db.Column(db.Integer, primary_key=True)
    bill_id = db.Column(db.Integer, db.ForeignKey('bills.id'), nullable=False, unique=True)
    
    # Full text content
    full_text = db.Column(db.Text)
    
    # Structured data (stored as JSON)
    sections = db.Column(db.JSON)  # List of {section: str, content: str}
    paragraphs = db.Column(db.JSON)  # List of paragraph strings
    
    # Links
    summary_link = db.Column(db.String(500))
    pdf_link = db.Column(db.String(500))
    
    # Timestamp
    fetched_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    def __repr__(self):
        return f'<BillContent for Bill ID {self.bill_id}>'
    
    def to_dict(self):
        """Convert to dictionary"""
        return {
            'id': self.id,
            'bill_id': self.bill_id,
            'sections': self.sections,
            'paragraphs': self.paragraphs,
            'summary_link': self.summary_link,
            'pdf_link': self.pdf_link,
            'fetched_at': self.fetched_at.isoformat() if self.fetched_at else None
        }


class SearchHistory(db.Model):
    """Track user searches for analytics (90-day retention)"""
    __tablename__ = 'search_history'
    
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)  # nullable for anonymous
    keyword = db.Column(db.String(200), index=True)
    results_count = db.Column(db.Integer)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    
    def __repr__(self):
        return f'<Search "{self.keyword}" at {self.timestamp}>'


class User(db.Model):
    """User accounts"""
    __tablename__ = 'users'
    
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(120), unique=True, nullable=False, index=True)
    username = db.Column(db.String(80), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    
    # Profile
    full_name = db.Column(db.String(200))
    is_active = db.Column(db.Boolean, default=True)
    is_admin = db.Column(db.Boolean, default=False)
    
    # Timestamps
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    last_login = db.Column(db.DateTime)
    
    # Relationships
    favorites = db.relationship('UserFavorite', backref='user', lazy='dynamic', cascade='all, delete-orphan')
    reading_history = db.relationship('UserReadingHistory', backref='user', lazy='dynamic', cascade='all, delete-orphan')
    searches = db.relationship('SearchHistory', backref='user', lazy='dynamic', cascade='all, delete-orphan')
    
    def set_password(self, password):
        """Hash and set password"""
        self.password_hash = generate_password_hash(password)
    
    def check_password(self, password):
        """Verify password"""
        return check_password_hash(self.password_hash, password)
    
    def __repr__(self):
        return f'<User {self.username}>'
    
    def to_dict(self):
        """Convert to dictionary"""
        return {
            'id': self.id,
            'email': self.email,
            'username': self.username,
            'full_name': self.full_name,
            'is_active': self.is_active,
            'is_admin': self.is_admin,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'last_login': self.last_login.isoformat() if self.last_login else None
        }


class UserFavorite(db.Model):
    """User bookmarked/favorite bills"""
    __tablename__ = 'user_favorites'
    
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, index=True)
    bill_id = db.Column(db.Integer, db.ForeignKey('bills.id'), nullable=False, index=True)
    
    # Metadata
    added_at = db.Column(db.DateTime, default=datetime.utcnow)
    notes = db.Column(db.Text)  # User's personal notes
    
    # Unique constraint
    __table_args__ = (db.UniqueConstraint('user_id', 'bill_id', name='unique_user_favorite'),)
    
    def __repr__(self):
        return f'<UserFavorite user={self.user_id} bill={self.bill_id}>'


class UserReadingHistory(db.Model):
    """Track what users read (Big Data analytics)"""
    __tablename__ = 'user_reading_history'
    
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True, index=True)  # nullable for anonymous
    bill_id = db.Column(db.Integer, db.ForeignKey('bills.id'), nullable=False, index=True)
    
    # Analytics data
    viewed_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    time_spent_seconds = db.Column(db.Integer)  # How long user read
    scroll_depth_percent = db.Column(db.Integer)  # How far user scrolled (0-100)
    source = db.Column(db.String(50))  # 'search', 'favorite', 'recommendation'
    
    def __repr__(self):
        return f'<ReadingHistory user={self.user_id} bill={self.bill_id}>'


class BillVersion(db.Model):
    """Historical versions of bills (track changes over time)"""
    __tablename__ = 'bill_versions'
    
    id = db.Column(db.Integer, primary_key=True)
    bill_id = db.Column(db.Integer, db.ForeignKey('bills.id'), nullable=False, index=True)
    
    # Version info
    version_number = db.Column(db.Integer, nullable=False)
    version_date = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    change_type = db.Column(db.String(50))  # 'introduced', 'amended', 'passed', 'rejected'
    
    # Content snapshot
    title = db.Column(db.String(500))
    status = db.Column(db.String(100))
    full_text = db.Column(db.Text)
    sections = db.Column(db.JSON)
    
    # Change summary
    changes_summary = db.Column(db.Text)  # What changed from previous version

    # Source, document stage & amendment provenance (Phase 5)
    source_name = db.Column(db.String(100))
    source_url = db.Column(db.String(500))
    pdf_url = db.Column(db.String(500))
    document_stage = db.Column(db.String(50))
    content_hash = db.Column(db.String(64), index=True)
    is_official_amendment = db.Column(db.Boolean, default=False)
    verification_status = db.Column(db.String(50), default='baseline')
    diff_payload = db.Column(db.JSON)

    def __repr__(self):
        return f'<BillVersion bill={self.bill_id} v{self.version_number}>'

    def to_dict(self, include_full_text=False):
        """Convert to dictionary for API responses."""
        data = {
            'id': self.id,
            'bill_id': self.bill_id,
            'version_number': self.version_number,
            'version_date': self.version_date.isoformat() if self.version_date else None,
            'change_type': self.change_type,
            'title': self.title,
            'status': self.status,
            'changes_summary': self.changes_summary,
            'source_name': self.source_name,
            'source_url': self.source_url,
            'pdf_url': self.pdf_url,
            'document_stage': self.document_stage,
            'content_hash': self.content_hash,
            'is_official_amendment': bool(self.is_official_amendment),
            'verification_status': self.verification_status,
            'diff_payload': self.diff_payload,
        }
        if include_full_text:
            data['full_text'] = self.full_text
            data['sections'] = self.sections
        return data


class BillSummary(db.Model):
    """AI-generated summaries of bills"""
    __tablename__ = 'bill_summaries'
    
    id = db.Column(db.Integer, primary_key=True)
    bill_id = db.Column(db.Integer, db.ForeignKey('bills.id'), nullable=False, unique=True)
    
    # Main summary
    summary = db.Column(db.Text)  # Full AI-generated summary
    summary_type = db.Column(db.String(50))  # 'extractive', 'quick', 'full'
    confidence = db.Column(db.Float, default=0.5)  # Confidence score 0-1
    
    # Legacy fields (for future enhancements)
    short_summary = db.Column(db.Text)  # 2-3 sentences
    detailed_summary = db.Column(db.Text)  # 1-2 paragraphs
    key_points = db.Column(db.JSON)  # List of bullet points
    
    # NLP analytics (future)
    sentiment_score = db.Column(db.Float)  # -1 to 1
    complexity_score = db.Column(db.Float)  # 0 to 10
    keywords = db.Column(db.JSON)  # Top keywords with weights
    topics = db.Column(db.JSON)  # Topic modeling results
    
    # Metadata
    generated_at = db.Column(db.DateTime, default=datetime.utcnow)
    model_version = db.Column(db.String(100))  # Which AI model generated it (e.g. 'groq_groq/compound', 'local_lora_...', 'rule_based_extractive_v1')
    guardrail_applied = db.Column(db.Boolean, default=True)  # Disclaimer appended
    guardrail_version = db.Column(db.String(50))  # Identifier for the disclaimer/guardrail set used
    
    def __repr__(self):
        return f'<BillSummary bill={self.bill_id}>'
    
    def to_dict(self):
        """Convert to dictionary"""
        return {
            'id': self.id,
            'bill_id': self.bill_id,
            'summary': self.summary,
            'summary_type': self.summary_type,
            'confidence': self.confidence,
            'model_version': self.model_version,
            'guardrail_applied': self.guardrail_applied,
            'guardrail_version': self.guardrail_version,
            'sentiment_score': self.sentiment_score,
            'generated_at': self.generated_at.isoformat() if self.generated_at else None
        }


class SearchAnalytics(db.Model):
    """Aggregated search analytics (long-term storage)"""
    __tablename__ = 'search_analytics'
    
    id = db.Column(db.Integer, primary_key=True)
    
    # Aggregation period
    period_start = db.Column(db.Date, nullable=False, index=True)
    period_end = db.Column(db.Date, nullable=False)
    period_type = db.Column(db.String(20))  # 'daily', 'weekly', 'monthly'
    
    # Aggregated data
    keyword = db.Column(db.String(200), index=True)
    search_count = db.Column(db.Integer)
    unique_users = db.Column(db.Integer)
    avg_results = db.Column(db.Float)
    
    # Unique constraint
    __table_args__ = (db.UniqueConstraint('period_start', 'period_type', 'keyword', name='unique_period_keyword'),)
    
    def __repr__(self):
        return f'<SearchAnalytics {self.keyword} {self.period_start}>'


class UserSubscription(db.Model):
    """User alert subscriptions for automated notifications"""
    __tablename__ = 'user_subscriptions'
    
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(200), nullable=False, index=True)
    
    # Subscription preferences
    specific_bills = db.Column(db.JSON)  # List of bill IDs the user specifically wants to track
    keywords = db.Column(db.JSON)  # List of keywords: ["animal welfare", "tax", "gaming"]
    ministries = db.Column(db.JSON)  # List of ministries to track
    is_active = db.Column(db.Boolean, default=True, index=True)
    
    # Notification preferences
    email_frequency = db.Column(db.String(20), default='instant')  # 'instant', 'daily', 'weekly'
    last_notified = db.Column(db.DateTime)  
    
    # Metadata
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Relationships
    notifications = db.relationship('BillNotification', backref='subscription', lazy='dynamic', cascade='all, delete-orphan')
    
    def __repr__(self):
        return f'<UserSubscription {self.email} - {len(self.keywords or [])} keywords>'
    
    def to_dict(self):
        return {
            'id': self.id,
            'email': self.email,
            'specific_bills': self.specific_bills or [],
            'keywords': self.keywords or [],
            'ministries': self.ministries or [],
            'is_active': self.is_active,
            'email_frequency': self.email_frequency,
            'last_notified': self.last_notified.isoformat() if self.last_notified else None,
            'created_at': self.created_at.isoformat()
        }


class BillNotification(db.Model):
    """Track every notification event (welcome, new bill, status, amendment, digest)."""
    __tablename__ = 'bill_notifications'
    
    id = db.Column(db.Integer, primary_key=True)
    subscription_id = db.Column(db.Integer, db.ForeignKey('user_subscriptions.id'), nullable=False, index=True)
    bill_id = db.Column(db.Integer, db.ForeignKey('bills.id'), nullable=False, index=True)
    
    # Notification details
    notification_type = db.Column(db.String(40), default='welcome', index=True)  # 'welcome', 'new_bill', 'status_update', 'amendment_update', 'daily_digest', 'weekly_digest'
    matched_keywords = db.Column(db.JSON)  # Which keywords matched
    summary_sent = db.Column(db.Text)  # Cached summary sent in email
    bill_status = db.Column(db.String(100))  # Bill status snapshot when queued
    idempotency_key = db.Column(db.String(220), unique=True, nullable=True, index=True)
    
    # Email tracking
    delivery_status = db.Column(db.String(20), default='pending', index=True)  # 'pending', 'sent', 'failed'
    delivery_error = db.Column(db.Text, nullable=True)
    retry_count = db.Column(db.Integer, default=0)
    last_attempt_at = db.Column(db.DateTime, nullable=True)
    email_sent = db.Column(db.Boolean, default=False, index=True)
    email_sent_at = db.Column(db.DateTime)
    email_opened = db.Column(db.Boolean, default=False)
    email_clicked = db.Column(db.Boolean, default=False)
    
    # Metadata
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    
    def __repr__(self):
        return f'<BillNotification id:{self.id} sub:{self.subscription_id} bill:{self.bill_id} type:{self.notification_type}>'
    
    def to_dict(self):
        status = self.delivery_status or ('sent' if self.email_sent else 'pending')
        return {
            'id': self.id,
            'subscription_id': self.subscription_id,
            'bill_id': self.bill_id,
            'notification_type': self.notification_type or 'welcome',
            'matched_keywords': self.matched_keywords or [],
            'bill_status': self.bill_status,
            'delivery_status': status,
            'delivery_error': self.delivery_error,
            'retry_count': self.retry_count or 0,
            'last_attempt_at': self.last_attempt_at.isoformat() if self.last_attempt_at else None,
            'idempotency_key': self.idempotency_key,
            'email_sent': bool(self.email_sent),
            'email_sent_at': self.email_sent_at.isoformat() if self.email_sent_at else None,
            'created_at': self.created_at.isoformat() if self.created_at else None,
        }


class IngestionRun(db.Model):
    """Audit log and lock state for parliamentary data ingestion runs."""
    __tablename__ = 'ingestion_runs'

    id = db.Column(db.Integer, primary_key=True)
    source = db.Column(db.String(100), nullable=False, index=True)
    trigger_type = db.Column(db.String(50), default='manual')
    started_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    finished_at = db.Column(db.DateTime, nullable=True)
    status = db.Column(db.String(50), default='running', index=True)
    bills_checked = db.Column(db.Integer, default=0)
    bills_created = db.Column(db.Integer, default=0)
    bills_updated = db.Column(db.Integer, default=0)
    versions_created = db.Column(db.Integer, default=0)
    ambiguous_matches = db.Column(db.Integer, default=0)
    errors_json = db.Column(db.JSON)
    details_json = db.Column(db.JSON)

    def __repr__(self):
        return f'<IngestionRun {self.id} {self.source} {self.status}>'

    def to_dict(self):
        return {
            'id': self.id,
            'source': self.source,
            'trigger_type': self.trigger_type,
            'started_at': self.started_at.isoformat() if self.started_at else None,
            'finished_at': self.finished_at.isoformat() if self.finished_at else None,
            'status': self.status,
            'bills_checked': self.bills_checked or 0,
            'bills_created': self.bills_created or 0,
            'bills_updated': self.bills_updated or 0,
            'versions_created': self.versions_created or 0,
            'ambiguous_matches': self.ambiguous_matches or 0,
            'errors_json': self.errors_json or [],
            'details_json': self.details_json or {},
        }


class BillMatchReview(db.Model):
    """Queue of ambiguous external-to-local bill matches awaiting manual review."""
    __tablename__ = 'bill_match_reviews'

    id = db.Column(db.Integer, primary_key=True)
    source_name = db.Column(db.String(100), nullable=False)
    external_bill_number = db.Column(db.String(50))
    external_bill_year = db.Column(db.Integer)
    external_house = db.Column(db.String(50))
    external_title = db.Column(db.String(500), nullable=False)
    external_url = db.Column(db.String(500))
    candidate_bill_id = db.Column(db.Integer, db.ForeignKey('bills.id'), nullable=True, index=True)
    match_reason = db.Column(db.String(500))
    status = db.Column(db.String(50), default='pending', index=True)
    raw_payload = db.Column(db.JSON)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    resolved_at = db.Column(db.DateTime, nullable=True)

    def __repr__(self):
        return f'<BillMatchReview {self.id} {self.status}>'

    def to_dict(self):
        return {
            'id': self.id,
            'source_name': self.source_name,
            'external_bill_number': self.external_bill_number,
            'external_bill_year': self.external_bill_year,
            'external_house': self.external_house,
            'external_title': self.external_title,
            'external_url': self.external_url,
            'candidate_bill_id': self.candidate_bill_id,
            'match_reason': self.match_reason,
            'status': self.status,
            'raw_payload': self.raw_payload,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'resolved_at': self.resolved_at.isoformat() if self.resolved_at else None,
        }
