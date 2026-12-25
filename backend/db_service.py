"""
Database Service - On-Demand Population
Integrates PRS scraper with database
"""
import sys
import os
import re

# Add project root to path
project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, project_root)

from models import db, Bill, BillContent, SearchHistory, User, UserFavorite, UserReadingHistory, BillVersion, BillSummary
from datetime import datetime
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
# Import API-based AI service (Groq with custom prompt)
from ai_service import generate_bill_summary, generate_quick_summary
# Import the original working scraper
from src.scraping.prs_billtrack_scraper import PRSBillTrackScraper


_SEARCH_STOPWORDS = frozenset({
    "what", "which", "who", "whom", "when", "where", "why", "how",
    "is", "are", "was", "were", "be", "been", "being", "do", "does", "did",
    "has", "have", "had", "the", "a", "an", "of", "to", "for", "and", "or",
    "in", "on", "at", "by", "with", "without", "from", "than", "that", "this",
    "these", "those", "it", "its", "me", "my", "mine", "i", "you", "your",
    "about", "please", "tell", "explain", "summarize", "describe", "give",
    "know", "want", "need", "can", "could", "would", "should", "may", "might",
    "regarding", "main", "key", "provisions", "features", "purpose", "status",
    "current", "latest", "overview", "summary", "act", "passed", "draft",
})


def _extract_search_terms(keyword: str) -> list[str]:
    """Break a search query into meaningful, matchable terms.

    A natural-language question ("What is the Digital Personal Data Protection
    Bill 2023 about?") must not be passed whole to an ILIKE '%...%' filter --
    the full sentence matches zero titles.  Strip function words and split so
    the DB search can OR across ['digital', 'personal', 'data', 'protection',
    'bill', '2023'].  Falls back to the trimmed query when nothing meaningful
    remains.
    """
    words = re.findall(r"\w+", keyword.lower())
    terms = [w for w in words if w not in _SEARCH_STOPWORDS and len(w) > 1]
    # Dedupe (keeps order) so repeated words don't skew ranking.
    return list(dict.fromkeys(terms)) or [keyword.strip().lower()]


def search_bills(keyword, app, user_id=None, allow_live_scrape=None):
    """Search bills in SQLite using tokenized multi-keyword & partial matching.

    Avoids automatic live PRS web scraping during normal searches unless
    explicitly requested via ``allow_live_scrape=True`` or
    ``VIDHANAI_LIVE_PRS_SEARCH_BACKFILL=1``.
    """
    if allow_live_scrape is None:
        allow_live_scrape = os.environ.get("VIDHANAI_LIVE_PRS_SEARCH_BACKFILL", "0") == "1"

    with app.app_context():
        keyword_norm = keyword.strip().lower()
        terms = _extract_search_terms(keyword)

        def _query_db():
            """OR-match terms across title/metadata/bill_id; terms/phrase over content."""
            title_rows = Bill.query.filter(
                or_(*[Bill.title.ilike(f"%{t}%") for t in terms])
            ).all()

            meta_filters = [
                *[Bill.ministry.ilike(f"%{t}%") for t in terms],
                *[Bill.status.ilike(f"%{t}%") for t in terms],
                *[Bill.bill_id.ilike(f"%{t}%") for t in terms],
                *[Bill.house.ilike(f"%{t}%") for t in terms],
            ]
            meta_rows = Bill.query.filter(or_(*meta_filters)).all()

            content_filters = [
                BillContent.full_text.ilike(f"%{keyword_norm}%"),
                BillContent.sections.cast(db.String).ilike(f"%{keyword_norm}%"),
                BillContent.paragraphs.cast(db.String).ilike(f"%{keyword_norm}%"),
            ]
            if len(terms) > 1:
                # Also allow content match when every search term appears in full_text
                from sqlalchemy import and_
                content_filters.append(and_(*[BillContent.full_text.ilike(f"%{t}%") for t in terms]))

            content_rows = (
                Bill.query.join(
                    BillContent, Bill.id == BillContent.bill_id, isouter=True
                )
                .filter(or_(*content_filters))
                .all()
            )

            seen_ids = set()
            combined = []
            for bill in title_rows + meta_rows + content_rows:
                if bill.id not in seen_ids:
                    seen_ids.add(bill.id)
                    combined.append(bill)
            return combined

        db_results = _query_db()
        print(
            f"Found {len(db_results)} bills in database (terms={terms}) "
            f"for '{keyword}'"
        )

        # Opt-in live PRS backfill only (disabled by default to avoid slow scraping)
        if allow_live_scrape and len(db_results) < 3:
            print(f"Scraping ALL bills from PRS for '{keyword}'...")
            scraper = PRSBillTrackScraper()
            prs_bills = scraper.fetch_bill_list(max_items=None)

            new_bills = []
            for bill_data in prs_bills:
                haystack = " ".join(
                    str(bill_data.get(k, "")).lower()
                    for k in ("title", "ministry", "status")
                )
                if not any(t in haystack for t in terms):
                    continue

                url = bill_data.get("url", "")
                bill_id = (
                    url.rstrip("/").split("/")[-1]
                    if url
                    else bill_data.get("title", "")[:50]
                )
                if Bill.query.filter_by(bill_id=bill_id).first():
                    continue

                new_bill = Bill(
                    bill_id=bill_id,
                    title=bill_data["title"],
                    ministry=bill_data.get("ministry"),
                    status=bill_data.get("status"),
                    url=bill_data["url"],
                )
                db.session.add(new_bill)
                new_bills.append(new_bill)

            if new_bills:
                db.session.commit()
                print(f"Added {len(new_bills)} new bills to database")

            db_results = _query_db()

        # Rank by multi-keyword coverage, phrase match, metadata overlap, and status
        term_str = " ".join(terms)
        query_words = set(re.findall(r"\w+", term_str))
        year_match = re.search(r"\b(20\d{2})\b", term_str)

        def relevance_score(bill):
            score = 0
            title = (bill.title or "").lower()
            ministry = (bill.ministry or "").lower()
            bill_id = (bill.bill_id or "").lower()
            status = (bill.status or "").lower()
            meta_haystack = f"{title} {ministry} {status} {bill_id}"

            matched_terms = sum(1 for t in terms if t in meta_haystack)
            if len(terms) > 1 and matched_terms == len(terms):
                score += 300
            score += matched_terms * 25

            # Phrase bonus: query terms appear in order in the title
            title_words = re.findall(r"\w+", title)
            q_idx = 0
            for tw in title_words:
                if q_idx < len(terms):
                    qw = terms[q_idx]
                    if qw == tw or (qw.endswith("s") and qw[:-1] == tw) or (tw.endswith("s") and tw[:-1] == qw):
                        q_idx += 1
            if q_idx == len(terms):
                score += 200

            title_set = set(title_words)
            score += len(query_words & title_set) * 15

            for qw in query_words:
                for tw in title_set:
                    if qw != tw and (qw.startswith(tw) or tw.startswith(qw)) and len(qw) > 4 and len(tw) > 4:
                        score += 8

            if year_match and year_match.group(1) in (title, bill_id):
                score += 100

            status_rank = {
                "passed": 50,
                "assented": 45,
                "lapsed": 30,
                "in committee": 20,
                "draft": 10,
                "rules": 5,
                "withdrawn": 1,
            }
            score += status_rank.get(status, 0)

            if re.match(r"^the\s+\w+.*bill.*\d{4}$", title):
                score += 15

            return score

        # When multiple meaningful terms are entered and >= 1 bill matches ALL terms
        # in metadata/title, prioritize those strict multi-keyword matches first.
        if len(terms) > 1:
            strict_matches = [
                b for b in db_results
                if all(
                    t in f"{b.title or ''} {b.ministry or ''} {b.status or ''} {b.bill_id or ''}".lower()
                    for t in terms
                )
            ]
            if strict_matches:
                db_results = strict_matches

        db_results.sort(key=relevance_score, reverse=True)

        search_log = SearchHistory(
            keyword=keyword,
            results_count=len(db_results),
            user_id=user_id,
        )
        db.session.add(search_log)
        db.session.commit()

        return [bill.to_dict() for bill in db_results]

def get_bill_content(bill_id, app, user_id=None, track_reading=True):
    """
    Get bill content - fetch from DB or scrape if needed
    
    Workflow:
    1. Check if content exists in DB
    2. If not, scrape from PRS
    3. Save to DB
    4. Track reading history (Big Data analytics)
    5. Return formatted content
    
    Args:
        bill_id: Bill identifier (can be numeric id or string bill_id)
        app: Flask app context
        user_id: User ID for tracking (optional)
        track_reading: Whether to track in reading history
    """
    with app.app_context():
        # 1. Find bill - try numeric ID first, then string bill_id
        bill = None
        try:
            # Try as numeric ID
            numeric_id = int(bill_id)
            bill = Bill.query.get(numeric_id)
        except (ValueError, TypeError):
            pass
        
        # If not found, try as string bill_id
        if not bill:
            bill = Bill.query.filter_by(bill_id=str(bill_id)).first()
        
        if not bill:
            return {'error': 'Bill not found in database'}
        
        # 2. Check if content exists
        if bill.content:
            print(f"Content found in database (fetched {bill.content.fetched_at})")
            content_data = {
                'bill': bill.to_dict(),
                'content': bill.content.to_dict(),
                'full_text': bill.content.full_text,
                'source': 'database'
            }
        else:
            # 3. Scrape content from PRS
            print(f"Attempting to fetch content from PRS for bill: {bill.title}")
            
            # Check if bill has a valid URL
            if not bill.url:
                print(f"Bill has no URL - cannot scrape content")
                return {
                    'error': 'Bill URL not available',
                    'bill': bill.to_dict(),
                    'content': None,
                    'source': 'unavailable'
                }
            
            # Try to scrape content
            scraper = PRSBillTrackScraper()
            print(f"Scraping from URL: {bill.url}")
            scraped_data = scraper.fetch_bill_content(bill.url)
            
            if not scraped_data or not scraped_data.get('full_text'):
                print(f"Failed to scrape content - saving placeholder to avoid infinite retries")
                scraped_data = {
                    'full_text': 'Content not available in HTML format on PRS India. Please refer to the PDF.',
                    'sections': [],
                    'paragraphs': ['Content not available in HTML format on PRS India. Please refer to the PDF.']
                }
            
            # 4. Save to database
            print(f"Saving scraped content to database...")
            bill_content = BillContent(
                bill_id=bill.id,
                full_text=scraped_data.get('full_text'),
                sections=scraped_data.get('sections', []),
                paragraphs=scraped_data.get('paragraphs', []),
                summary_link=scraped_data.get('summary_link'),
                pdf_link=scraped_data.get('pdf_link')
            )
            db.session.add(bill_content)
            
            # Update bill metadata if scraped from detail page
            if scraped_data.get('ministry') and scraped_data['ministry'] != 'Unknown':
                bill.ministry = scraped_data['ministry']
                print(f"Updated bill ministry: {bill.ministry}")
            if scraped_data.get('introduction_date'):
                bill.introduction_date = scraped_data['introduction_date']
                print(f"Updated bill introduction date: {bill.introduction_date}")
            
            db.session.commit()
            db.session.refresh(bill)  # Refresh to get the latest data
            
            print(f"Content saved to database successfully")
            
            content_data = {
                'bill': bill.to_dict(),
                'content': bill_content.to_dict(),
                'full_text': scraped_data.get('full_text'),
                'source': 'scraped'
            }
        
        # 5. Track reading history (Big Data analytics)
        if track_reading:
            reading_record = UserReadingHistory(
                user_id=user_id,  # Can be None for anonymous
                bill_id=bill.id,
                source='search'  # Can be 'search', 'favorite', 'recommendation'
            )
            db.session.add(reading_record)
            db.session.commit()
            print(f"Reading history tracked")
        
        return content_data


def get_database_stats(app):
    """Get live database and AI index statistics"""
    with app.app_context():
        import ai_service
        bills_count = Bill.query.count()
        content_count = BillContent.query.count()
        versions_count = BillVersion.query.count()
        summaries_count = BillSummary.query.count()
        searches_count = SearchHistory.query.count()
        users_count = User.query.count()

        vectors_count = 0
        import os as _os
        if _os.environ.get("VIDHANAI_DEMO_MODE", "0") != "1":
            try:
                from services.vector_service import DEFAULT_CHROMA_PATH, DEFAULT_COLLECTION_NAME, get_vector_count
                vectors_count = get_vector_count(DEFAULT_CHROMA_PATH, DEFAULT_COLLECTION_NAME)
            except Exception:
                pass

        # Count unique search keywords
        unique_keywords = db.session.query(SearchHistory.keyword).distinct().count()

        recent_searches = SearchHistory.query.order_by(
            SearchHistory.timestamp.desc()
        ).limit(5).all()

        tools_count = 8
        try:
            from agents import get_tool_inventory
            tools_count = len(get_tool_inventory())
        except Exception:
            pass

        from sqlalchemy import func
        status_rows = (
            db.session.query(Bill.status, func.count(Bill.id).label('bill_count'))
            .group_by(Bill.status)
            .order_by(func.count(Bill.id).desc())
            .all()
        )
        status_distribution = [
            {'status': (r.status or 'Unknown').strip() or 'Unknown', 'bill_count': int(r.bill_count)}
            for r in status_rows
        ]

        viewed_rows = (
            db.session.query(Bill, func.count(UserReadingHistory.id).label('view_count'))
            .join(UserReadingHistory, UserReadingHistory.bill_id == Bill.id)
            .group_by(Bill.id)
            .order_by(func.count(UserReadingHistory.id).desc(), Bill.id.desc())
            .limit(6)
            .all()
        )
        trending_bills = [
            {
                'id': b.id,
                'bill_id': b.bill_id,
                'title': b.title,
                'ministry': b.ministry,
                'status': b.status,
                'url': b.url,
                'view_count': int(vc),
            }
            for b, vc in viewed_rows
        ]
        if len(trending_bills) < 6:
            seen_ids = {tb['id'] for tb in trending_bills}
            recent_bills = (
                Bill.query
                .order_by(Bill.introduction_date.desc().nulls_last(), Bill.id.desc())
                .limit(12)
                .all()
            )
            for b in recent_bills:
                if b.id not in seen_ids:
                    trending_bills.append({
                        'id': b.id,
                        'bill_id': b.bill_id,
                        'title': b.title,
                        'ministry': b.ministry,
                        'status': b.status,
                        'url': b.url,
                        'view_count': 0,
                    })
                    seen_ids.add(b.id)
                if len(trending_bills) >= 6:
                    break

        return {
            'total_bills': bills_count,
            'bills_with_content': content_count,
            'total_versions': versions_count,
            'total_summaries': summaries_count,
            'total_vectors': vectors_count,
            'total_searches': searches_count,
            'total_users': users_count,
            'favorites_count': UserFavorite.query.count(),
            'reading_events_count': UserReadingHistory.query.count(),
            'unique_keywords': unique_keywords,
            'active_model': f"groq/{ai_service.GROQ_MODEL_NAME}",
            'agent_tools_count': tools_count,
            'status_distribution': status_distribution,
            'trending_bills': trending_bills,
            'recent_searches': [
                {
                    'keyword': s.keyword,
                    'results': s.results_count,
                    'timestamp': s.timestamp.isoformat()
                }
                for s in recent_searches
            ]
        }


# ============================================================================
# BIG DATA ANALYTICS FUNCTIONS
# ============================================================================

def create_user(email, username, password, full_name=None, app=None):
    """Create new user account"""
    import re
    from sqlalchemy import func

    email_clean = (email or "").strip()
    username_clean = (username or "").strip()
    if not email_clean or not username_clean or not password:
        return {'error': 'Email, username, and password are required', 'status': 400}
    if not re.match(r'^[^\s@]+@[^\s@]+\.[^\s@]+$', email_clean):
        return {'error': 'Please enter a valid email address.', 'status': 400}
    if len(username_clean) < 3 or len(username_clean) > 80:
        return {'error': 'Username must be between 3 and 80 characters.', 'status': 400}
    if len(str(password)) < 8:
        return {'error': 'Password must be at least 8 characters long.', 'status': 400}

    with app.app_context():
        # Check if user exists (case-insensitive)
        if User.query.filter(func.lower(User.email) == email_clean.lower()).first():
            return {'error': 'Email already registered'}
        if User.query.filter(func.lower(User.username) == username_clean.lower()).first():
            return {'error': 'Username already taken'}

        user = User(
            email=email_clean,
            username=username_clean,
            full_name=full_name
        )
        user.set_password(password)
        db.session.add(user)
        db.session.commit()

        return {'success': True, 'user': user.to_dict()}


def add_favorite(user_id, bill_id, notes=None, app=None):
    """Add bill to user favorites (validates bill exists first)."""
    with app.app_context():
        bill = None
        try:
            bill = Bill.query.get(int(bill_id))
        except (ValueError, TypeError):
            pass
        if bill is None and bill_id is not None:
            bill = Bill.query.filter_by(bill_id=str(bill_id).strip()).first()
        if bill is None:
            return {'error': 'Bill not found', 'status': 404}

        existing = UserFavorite.query.filter_by(
            user_id=user_id,
            bill_id=bill.id
        ).first()

        if existing:
            return {'error': 'Already in favorites', 'favorite_id': existing.id, 'status': 400}

        favorite = UserFavorite(
            user_id=user_id,
            bill_id=bill.id,
            notes=notes
        )
        db.session.add(favorite)
        db.session.commit()

        return {'success': True, 'favorite_id': favorite.id, 'bill_id': bill.id}


def track_bill_version(bill_id, change_type, changes_summary=None, app=None):
    """Track bill version changes (for trend analysis)"""
    with app.app_context():
        bill = Bill.query.get(bill_id)
        if not bill:
            return {'error': 'Bill not found'}
        
        # Get latest version number
        latest_version = BillVersion.query.filter_by(bill_id=bill_id).order_by(
            BillVersion.version_number.desc()
        ).first()
        
        version_number = (latest_version.version_number + 1) if latest_version else 1
        
        # Create new version
        version = BillVersion(
            bill_id=bill_id,
            version_number=version_number,
            change_type=change_type,
            title=bill.title,
            status=bill.status,
            full_text=bill.content.full_text if bill.content else None,
            sections=bill.content.sections if bill.content else None,
            changes_summary=changes_summary
        )
        db.session.add(version)
        db.session.commit()
        
        return {'success': True, 'version_number': version_number}


def get_trending_searches(app, days=7, limit=10):
    """Get trending search keywords (Big Data analytics)"""
    with app.app_context():
        from datetime import timedelta
        from sqlalchemy import func
        
        cutoff_date = datetime.utcnow() - timedelta(days=days)
        
        # Aggregate searches by keyword
        trending = db.session.query(
            SearchHistory.keyword,
            func.count(SearchHistory.id).label('search_count'),
            func.count(func.distinct(SearchHistory.user_id)).label('unique_users')
        ).filter(
            SearchHistory.timestamp >= cutoff_date
        ).group_by(
            SearchHistory.keyword
        ).order_by(
            func.count(SearchHistory.id).desc()
        ).limit(limit).all()
        
        return [
            {
                'keyword': row.keyword,
                'search_count': row.search_count,
                'unique_users': row.unique_users
            }
            for row in trending
        ]


def get_user_analytics(user_id, app):
    """Get user behavior analytics"""
    with app.app_context():
        from sqlalchemy import func
        from models import UserSubscription

        user = User.query.get(user_id)
        if not user:
            return {'error': 'User not found'}
        
        # Reading statistics
        total_reads = UserReadingHistory.query.filter_by(user_id=user_id).count()
        favorites_count = UserFavorite.query.filter_by(user_id=user_id).count()
        searches_count = SearchHistory.query.filter_by(user_id=user_id).count()
        active_subs = UserSubscription.query.filter(
            func.lower(UserSubscription.email) == (user.email or '').strip().lower(),
            UserSubscription.is_active == True,  # noqa: E712
        ).all()
        tracked_bills_count = sum(len(s.specific_bills or []) for s in active_subs)
        
        # Recent activity enriched with bill titles and metadata
        recent_reads = UserReadingHistory.query.filter_by(
            user_id=user_id
        ).order_by(
            UserReadingHistory.viewed_at.desc()
        ).limit(8).all()

        recent_activity = []
        for r in recent_reads:
            b = Bill.query.get(r.bill_id)
            recent_activity.append({
                'bill_id': r.bill_id,
                'bill_title': b.title if b else f'Bill #{r.bill_id}',
                'bill_slug': b.bill_id if b else None,
                'bill_ministry': b.ministry if b else None,
                'bill_status': b.status if b else None,
                'bill_url': b.url if b else None,
                'viewed_at': r.viewed_at.isoformat(),
                'time_spent': r.time_spent_seconds,
                'scroll_depth': r.scroll_depth_percent,
            })
        
        return {
            'user': user.to_dict(),
            'stats': {
                'total_reads': total_reads,
                'favorites': favorites_count,
                'searches': searches_count,
                'active_subscriptions': len(active_subs),
                'tracked_bills': tracked_bills_count,
            },
            'recent_activity': recent_activity,
        }


def get_ministry_analytics(app):
    """Get bill distribution by normalized ministry (merging case/prefix variants)"""
    with app.app_context():
        import re
        from sqlalchemy import func
        
        ministry_stats = db.session.query(
            Bill.ministry,
            func.count(Bill.id).label('bill_count')
        ).filter(
            Bill.ministry.isnot(None),
            Bill.ministry != ''
        ).group_by(
            Bill.ministry
        ).order_by(
            func.count(Bill.id).desc()
        ).all()

        lowercase_words = {'and', 'of', 'for', 'the', 'in', 'on'}
        keep_upper = {'IT', 'MSME'}
        merged = {}
        labels = {}
        for row in ministry_stats:
            raw = re.sub(r'\s+', ' ', str(row.ministry or '')).strip()
            stripped = re.sub(r'^ministry\s+of\s+', '', raw, flags=re.IGNORECASE).strip()
            if not stripped:
                continue
            key = stripped.lower()
            if key not in labels:
                formatted_words = []
                for idx, w in enumerate(stripped.split(' ')):
                    bare = re.sub(r'[^a-zA-Z]', '', w).upper()
                    if bare in keep_upper:
                        formatted_words.append(w.upper())
                    elif idx > 0 and w.lower() in lowercase_words:
                        formatted_words.append(w.lower())
                    else:
                        formatted_words.append(w.lower().capitalize())
                labels[key] = ' '.join(formatted_words)
            merged[key] = merged.get(key, 0) + int(row.bill_count)

        ordered = sorted(merged.items(), key=lambda kv: (-kv[1], labels[kv[0]]))
        return [
            {
                'ministry': labels[k],
                'bill_count': count,
            }
            for k, count in ordered
        ]


def get_reading_heatmap(app, days=30):
    """Get reading activity heatmap (hour of day x day of week)"""
    with app.app_context():
        from datetime import timedelta
        from sqlalchemy import func
        
        cutoff_date = datetime.utcnow() - timedelta(days=days)
        dialect_name = db.engine.dialect.name
        if dialect_name == 'postgresql':
            dow_expr = func.extract('dow', UserReadingHistory.viewed_at)
            hour_expr = func.extract('hour', UserReadingHistory.viewed_at)
        else:
            dow_expr = func.strftime('%w', UserReadingHistory.viewed_at)
            hour_expr = func.strftime('%H', UserReadingHistory.viewed_at)

        heatmap_data = db.session.query(
            dow_expr.label('day_of_week'),
            hour_expr.label('hour'),
            func.count(UserReadingHistory.id).label('views')
        ).filter(
            UserReadingHistory.viewed_at >= cutoff_date
        ).group_by(
            'day_of_week', 'hour'
        ).all()
        
        return [
            {
                'day_of_week': int(row.day_of_week),  # 0=Sunday, 6=Saturday
                'hour': int(row.hour),  # 0-23
                'views': row.views
            }
            for row in heatmap_data
        ]


def get_or_generate_bill_summary(bill_id, app):
    """
    Get AI-generated summary for a bill
    If summary exists, return it; otherwise generate and save
    
    Args:
        bill_id: Bill identifier (numeric id or string bill_id)
        app: Flask app context
    
    Returns:
        dict with summary data or error
    """
    with app.app_context():
        # 1. Find bill
        bill = None
        try:
            numeric_id = int(bill_id)
            bill = Bill.query.get(numeric_id)
        except (ValueError, TypeError):
            pass
        
        if not bill:
            bill = Bill.query.filter_by(bill_id=str(bill_id)).first()
        
        if not bill:
            return {'error': 'Bill not found'}
        
        # 2. Check if summary exists
        if bill.summary:
            print(f"[OK] Summary found in database (generated {bill.summary.generated_at}, model={bill.summary.model_version})")
            return {
                'summary': bill.summary.summary,
                'summary_type': bill.summary.summary_type,
                'model_version': bill.summary.model_version,
                'guardrail_applied': bill.summary.guardrail_applied,
                'generated_at': bill.summary.generated_at.isoformat(),
                'confidence': bill.summary.confidence,
                'source': 'database'
            }
        
        # 3. Check if content exists - DON'T generate summary without content
        if not bill.content:
            return {'error': 'Bill content not available yet. Please wait for content to be scraped.'}
        
        # 4. Generate new summary (only when content exists)
        print(f"[AI] Generating AI summary for bill...")
        
        # Full summary with content analysis using API
        bill_data = bill.to_dict()
        content_data = {
            'full_text': bill.content.full_text,
            'sections': bill.content.sections,
            'paragraphs': bill.content.paragraphs
        }
        
        summary_result = generate_bill_summary(bill_data, content_data)
        
        # 5. Save to database
        bill_summary = BillSummary(
            bill_id=bill.id,
            summary=summary_result['summary'],
            summary_type=summary_result['summary_type'],
            confidence=summary_result.get('confidence', 0.5),
            model_version=summary_result.get('model_version'),
            guardrail_applied=summary_result.get('guardrail_applied', True),
            guardrail_version='v1.0',
        )
        db.session.add(bill_summary)
        # Two requests can race to generate the same bill (e.g. the regenerate
        # script and the live server, or a double-click): both see no cached
        # row, both generate (slow on CPU), and the loser's INSERT violates the
        # UNIQUE(bill_id) constraint. On conflict, keep the winner's row.
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            existing = BillSummary.query.filter_by(bill_id=bill.id).first()
            if existing is not None:
                print("[race] another request generated this summary first; using its row "
                      f"(model_version={existing.model_version})")
                return {
                    'summary': existing.summary,
                    'summary_type': existing.summary_type,
                    'model_version': existing.model_version,
                    'guardrail_applied': existing.guardrail_applied,
                    'generated_at': existing.generated_at.isoformat() if existing.generated_at else None,
                    'confidence': existing.confidence,
                    'source': 'database',
                }
            raise  # pragma: no cover - genuine error, not a race

        print(f"Summary saved to database (model_version={bill_summary.model_version})")

        return {
            'summary': summary_result['summary'],
            'summary_type': summary_result['summary_type'],
            'model_version': summary_result.get('model_version'),
            'guardrail_applied': summary_result.get('guardrail_applied', True),
            'generated_at': bill_summary.generated_at.isoformat(),
            'confidence': summary_result.get('confidence', 0.5),
            'sentiment_score': summary_result.get('sentiment_score'),
            'source': 'generated'
        }


def index_all_prs_bills(app):
    """
    Index ALL bills from PRS into database (one-time setup)
    This populates the database with all 938+ bills from PRS
    """
    with app.app_context():
        print("[START] Starting full PRS indexing...")
        
        scraper = PRSBillTrackScraper()
        prs_bills = scraper.fetch_bill_list(max_items=None)  # Fetch all bills
        
        print(f"[INFO] Found {len(prs_bills)} bills on PRS")
        
        new_count = 0
        updated_count = 0
        
        for bill_data in prs_bills:
            # Generate bill_id from URL
            url = bill_data.get('url', '')
            bill_id = url.rstrip('/').split('/')[-1] if url else bill_data.get('title', '')[:50]
            
            # Check if already in DB
            existing_bill = Bill.query.filter_by(bill_id=bill_id).first()
            
            if existing_bill:
                # Update metadata if changed
                if existing_bill.title != bill_data['title'] or \
                   existing_bill.ministry != bill_data.get('ministry') or \
                   existing_bill.status != bill_data.get('status'):
                    existing_bill.title = bill_data['title']
                    existing_bill.ministry = bill_data.get('ministry')
                    existing_bill.status = bill_data.get('status')
                    existing_bill.last_updated = datetime.utcnow()
                    updated_count += 1
            else:
                # Add new bill
                new_bill = Bill(
                    bill_id=bill_id,
                    title=bill_data['title'],
                    ministry=bill_data.get('ministry'),
                    status=bill_data.get('status'),
                    url=bill_data['url']
                )
                db.session.add(new_bill)
                new_count += 1
        
        db.session.commit()
        
        print(f"[DONE] Indexing complete!")
        print(f"   New bills added: {new_count}")
        print(f"   Bills updated: {updated_count}")
        print(f"   Total bills in DB: {Bill.query.count()}")
        
        return {
            'success': True,
            'new_bills': new_count,
            'updated_bills': updated_count,
            'total_bills': Bill.query.count()
        }

