"""
API Routes for Regulation Alert System
RESTful endpoints for frontend integration and Big Data analytics
"""
import hmac
import os
import threading
import time
import jwt
from collections import defaultdict, deque
from flask import Blueprint, request, jsonify, current_app
from sqlalchemy import func
from models import (
    db,
    Bill,
    BillContent,
    BillVersion,
    IngestionRun,
    BillMatchReview,
    User,
    UserFavorite,
    UserReadingHistory,
    SearchHistory,
    UserSubscription,
    BillNotification,
)
from datetime import datetime, timedelta
import db_service

# Create blueprint
api = Blueprint('api', __name__)

_JWT_ALGORITHM = 'HS256'
_JWT_ISSUER = 'vidhanai'
_TOKEN_MAX_AGE_SECONDS = 7 * 24 * 3600

_RATE_LOCK = threading.Lock()
_RATE_BUCKETS: dict[str, deque[float]] = defaultdict(deque)


def _enforce_rate_limit(bucket: str, max_calls: int = 30, window_s: int = 60):
    """Thread-safe in-memory sliding-window rate limiter for auth & AI endpoints."""
    if current_app.config.get('TESTING') and not current_app.config.get('VIDHANAI_ENABLE_RATE_LIMIT_IN_TESTS'):
        return None
    client_ip = (request.headers.get('X-Forwarded-For') or request.remote_addr or 'local').split(',')[0].strip()
    key = f"{bucket}:{client_ip}"
    now = time.monotonic()
    with _RATE_LOCK:
        dq = _RATE_BUCKETS[key]
        while dq and (now - dq[0]) > window_s:
            dq.popleft()
        if len(dq) >= max_calls:
            retry_after = max(1, int(window_s - (now - dq[0])))
            resp = jsonify({
                'success': False,
                'error': 'Too many requests. Please wait before trying again.',
                'retry_after_seconds': retry_after,
            })
            resp.status_code = 429
            resp.headers['Retry-After'] = str(retry_after)
            return resp
        dq.append(now)
    return None


def _issue_auth_token(user: User) -> str:
    """Issue a signed HS256 JWT for an active authenticated user."""
    now = datetime.utcnow()
    payload = {
        'iss': _JWT_ISSUER,
        'sub': str(user.id),
        'user_id': user.id,
        'email': user.email,
        'is_admin': bool(getattr(user, 'is_admin', False)),
        'iat': now,
        'exp': now + timedelta(seconds=_TOKEN_MAX_AGE_SECONDS),
    }
    return jwt.encode(payload, current_app.config['SECRET_KEY'], algorithm=_JWT_ALGORITHM)


def _get_authenticated_user():
    """Verify Bearer HS256 JWT (or HttpOnly cookie) and return the active User or None."""
    token = None
    auth_header = (request.headers.get('Authorization') or '').strip()
    if auth_header.lower().startswith('bearer '):
        token = auth_header[7:].strip()
    if not token:
        token = request.cookies.get('vidhanai_token')
    if not token:
        return None
    try:
        payload = jwt.decode(
            token,
            current_app.config['SECRET_KEY'],
            algorithms=[_JWT_ALGORITHM],
            issuer=_JWT_ISSUER,
            options={'require': ['sub', 'email', 'exp', 'iat', 'iss']},
        )
    except jwt.InvalidTokenError:
        return None
    try:
        user_id = int(payload.get('sub') or payload.get('user_id'))
    except (TypeError, ValueError):
        return None
    token_email = (payload.get('email') or '').strip().lower()
    if not user_id or not token_email:
        return None
    user = User.query.get(user_id)
    if not user or not user.is_active or (user.email or '').strip().lower() != token_email:
        return None
    return user


def _require_authenticated_user():
    """Require an authenticated active user; return (user, error_response_tuple)."""
    user = _get_authenticated_user()
    if user is None:
        return None, (jsonify({'success': False, 'error': 'Authentication required'}), 401)
    return user, None


def _require_user_ownership(target_user_id: int):
    """Require an authenticated user whose ID matches target_user_id."""
    user, err = _require_authenticated_user()
    if err is not None:
        return None, err
    if user.id != target_user_id:
        return None, (
            jsonify({'success': False, 'error': 'Forbidden: cannot access another user\'s resources'}),
            403,
        )
    return user, None


def _get_expected_n8n_secret() -> str:
    """Return configured shared secret for n8n internal webhook/callback endpoints."""
    return str(
        current_app.config.get('VIDHANAI_N8N_SECRET')
        or os.environ.get('VIDHANAI_N8N_SECRET', '')
    ).strip()


def _extract_n8n_secret_header() -> str | None:
    """Read shared secret header sent by n8n HTTP Request nodes."""
    for header_name in ('X-VidhanAI-Secret', 'X-Webhook-Secret'):
        val = request.headers.get(header_name)
        if val is not None:
            return val.strip()
    return None


def _require_n8n_or_admin():
    """Authorize internal cron endpoint via n8n shared secret or admin JWT."""
    provided = _extract_n8n_secret_header()
    expected = _get_expected_n8n_secret()
    if provided is not None:
        if expected and hmac.compare_digest(provided.encode('utf-8'), expected.encode('utf-8')):
            return True, None
        return False, (jsonify({'success': False, 'error': 'Forbidden: invalid shared secret'}), 403)

    user, err = _require_admin()
    if err is not None:
        return False, err
    return True, None


def _require_admin():
    """Require an authenticated active admin user; return (user, error_response_tuple)."""
    user = _get_authenticated_user()
    if user is None:
        return None, (jsonify({'success': False, 'error': 'Authentication required'}), 401)
    if not getattr(user, 'is_admin', False):
        return None, (jsonify({'success': False, 'error': 'Admin privileges required'}), 403)
    return user, None


# ============================================================================
# HEALTH CHECK
# ============================================================================

@api.route('/health', methods=['GET'])
def health_check():
    """Health check endpoint"""
    return jsonify({
        'status': 'healthy',
        'timestamp': datetime.utcnow().isoformat(),
        'service': 'Regulation Alert System API'
    }), 200


# ============================================================================
# SEARCH & BILLS
# ============================================================================

@api.route('/search', methods=['GET'])
def search_bills():
    """
    Search bills by keyword
    Query params: keyword, user_id (optional), page, per_page
    """
    keyword = request.args.get('keyword', '').strip()
    requested_user_id = request.args.get('user_id', type=int)
    if requested_user_id is not None:
        _owner, err = _require_user_ownership(requested_user_id)
        if err is not None:
            return err
        user_id = requested_user_id
    else:
        auth_user = _get_authenticated_user()
        user_id = auth_user.id if auth_user else None
    page = max(1, request.args.get('page', 1, type=int) or 1)
    per_page = min(max(1, request.args.get('per_page', 20, type=int) or 20), 200)

    # Validate pagination params
    page = max(1, page)
    per_page = min(max(1, per_page), 100)  # Cap at 100

    if not keyword:
        return jsonify({'error': 'Keyword is required'}), 400

    try:
        from flask import current_app
        results = db_service.search_bills(keyword, current_app, user_id=user_id)

        # Apply pagination
        total = len(results)
        total_pages = (total + per_page - 1) // per_page if total > 0 else 1
        page = min(page, total_pages)

        start = (page - 1) * per_page
        end = start + per_page
        paginated_results = results[start:end]

        return jsonify({
            'success': True,
            'keyword': keyword,
            'page': page,
            'per_page': per_page,
            'total': total,
            'total_pages': total_pages,
            'count': len(paginated_results),
            'results': paginated_results
        }), 200

    except Exception as e:
        return jsonify({'error': str(e)}), 500


@api.route('/semantic-search', methods=['GET'])
def semantic_search_endpoint():
    """
    Semantic search for bills using Vector DB (ChromaDB)
    Includes Gen AI input guardrails and configurable distance threshold.
    Query params: query, n_results (optional), max_distance (optional)
    """
    query = request.args.get('query', '').strip()
    n_results = min(max(1, request.args.get('n_results', 5, type=int) or 5), 25)
    max_distance = request.args.get('max_distance', type=float)

    if not query:
        return jsonify({'error': 'Query is required'}), 400
    if max_distance is not None and max_distance <= 0:
        return jsonify({'error': 'max_distance must be greater than 0'}), 400

    try:
        import ai_service

        # 1. Input Guardrails
        is_safe, error_message = ai_service.check_input_guardrails(query)
        if not is_safe:
            return jsonify({
                'success': False,
                'error': error_message,
                'is_guardrailed': True
            }), 403

        effective_threshold = ai_service.SEMANTIC_MAX_DISTANCE if max_distance is None else max_distance

        # Demo mode (e.g. Render Free 512 MB RAM): skip ChromaDB/PyTorch and
        # return grounded DB keyword matches transparently.
        if os.environ.get('VIDHANAI_DEMO_MODE', '0') == '1':
            from models import Bill
            tokens = [t for t in query.split() if len(t) >= 2]
            q_obj = Bill.query
            if tokens:
                conds = [db.or_(Bill.title.ilike(f'%{t}%'), Bill.ministry.ilike(f'%{t}%')) for t in tokens[:6]]
                q_obj = q_obj.filter(db.and_(*conds))
            hits = q_obj.order_by(Bill.introduction_date.desc().nullslast()).limit(n_results).all()
            if not hits and tokens:
                any_conds = [db.or_(Bill.title.ilike(f'%{t}%'), Bill.ministry.ilike(f'%{t}%')) for t in tokens[:6]]
                hits = Bill.query.filter(db.or_(*any_conds)).limit(n_results).all()
            db_results = [b.to_dict() for b in hits]
            return jsonify({
                'success': True,
                'query': query,
                'count': len(db_results),
                'results': db_results,
                'is_semantic': False,
                'mode': 'demo_keyword_fallback',
                'no_relevant_results': len(db_results) == 0,
                'threshold_applied': effective_threshold,
            }), 200

        # 2. Semantic Search execution with distance threshold
        semantic_results = ai_service.semantic_search(
            query, n_results=n_results, max_distance=effective_threshold
        )

        # 3. Map back to database bills (prefer canonical bill_id slug, fallback to url/official_source_url)
        slugs = [res['metadata'].get('bill_id') for res in semantic_results if res.get('metadata') and res['metadata'].get('bill_id')]
        urls = [res['metadata'].get('url') for res in semantic_results if res.get('metadata') and res['metadata'].get('url')]

        db_results = []
        if slugs or urls:
            from models import Bill
            by_slug = {}
            by_url = {}
            if slugs:
                for b in Bill.query.filter(Bill.bill_id.in_(slugs)).all():
                    by_slug[b.bill_id] = b
            if urls:
                for b in Bill.query.filter(db.or_(Bill.url.in_(urls), Bill.official_source_url.in_(urls))).all():
                    if b.url:
                        by_url[b.url] = b
                    if b.official_source_url:
                        by_url[b.official_source_url] = b

            seen_ids = set()
            for res in semantic_results:
                meta = res.get('metadata') or {}
                bill_obj = by_slug.get(meta.get('bill_id')) or by_url.get(meta.get('url'))
                if bill_obj is not None and bill_obj.id not in seen_ids:
                    db_results.append(bill_obj.to_dict())
                    seen_ids.add(bill_obj.id)

        if not db_results:
            return jsonify({
                'success': True,
                'query': query,
                'count': 0,
                'results': [],
                'is_semantic': True,
                'no_relevant_results': True,
                'threshold_applied': effective_threshold,
                'message': 'No relevant legislative bills found matching your query with sufficient confidence.'
            }), 200

        best_distance = min(
            (res['distance'] for res in semantic_results if res.get('distance') is not None),
            default=None,
        )

        return jsonify({
            'success': True,
            'query': query,
            'count': len(db_results),
            'results': db_results,
            'is_semantic': True,
            'no_relevant_results': False,
            'threshold_applied': effective_threshold,
            'best_distance': round(best_distance, 4) if best_distance is not None else None,
        }), 200

    except Exception as e:
        return jsonify({'error': str(e)}), 500


@api.route('/bills/<bill_id>', methods=['GET'])
def get_bill(bill_id):
    """
    Get bill content by ID
    Query params: user_id (optional), track_reading (optional)
    """
    requested_user_id = request.args.get('user_id', type=int)
    if requested_user_id is not None:
        _owner, err = _require_user_ownership(requested_user_id)
        if err is not None:
            return err
        user_id = requested_user_id
    else:
        auth_user = _get_authenticated_user()
        user_id = auth_user.id if auth_user else None
    track_reading = request.args.get('track_reading', 'false').lower() == 'true'
    
    try:
        from flask import current_app
        content = db_service.get_bill_content(
            bill_id, 
            current_app, 
            user_id=user_id,
            track_reading=track_reading
        )
        
        # --- Extract Bill and Content Data ---
        bill_data = {}
        content_data = {}
        content_error = None
        
        if 'error' in content:
            if 'bill' in content:
                bill_data = content['bill']
                content_error = content['error']
            else:
                return jsonify({'success': False, 'error': content['error']}), 404
        else:
            bill_data = content.get('bill', {})
            content_data = content.get('content', {})
        
        # Start building the response object
        response_data = {**bill_data}
        if content_data:
            raw_full_text = content.get('full_text') or ''
            content_payload = dict(content_data)
            if raw_full_text:
                content_payload['full_text'] = raw_full_text[:20000]
                content_payload['full_text_length'] = len(raw_full_text)
                content_payload['full_text_truncated'] = len(raw_full_text) > 20000
            response_data['content'] = content_payload
            
        # =========================================================
        # DYNAMICALLY GENERATE ADVANCED ML FEATURES
        # =========================================================
        import json
        
        # --- 1. Sentiment Analysis (via TextBlob) ---
        try:
            full_text = ''
            # content_data is BillContent.to_dict() which doesn't have full_text
            # The raw 'content' dict from db_service has full_text at the top level
            if content.get('full_text'):
                full_text = content['full_text']
            
            if full_text and len(full_text) > 50:
                import ai_service
                polarity = ai_service.analyze_sentiment(full_text)
                
                # Convert polarity score to distribution counts
                # Analyze individual paragraphs for richer distribution
                paragraphs = []
                if content_data and content_data.get('paragraphs'):
                    p = content_data['paragraphs']
                    if isinstance(p, list):
                        paragraphs = [x for x in p if isinstance(x, str) and len(x) > 20]
                    elif isinstance(p, str):
                        paragraphs = [s.strip() for s in p.split('\n\n') if len(s.strip()) > 20]
                
                # If we have paragraphs, analyze each for distribution
                dist = {"positive": 0, "neutral": 0, "negative": 0}
                if paragraphs:
                    for para in paragraphs[:30]:  # Cap at 30 for performance
                        try:
                            from textblob import TextBlob
                            p_score = TextBlob(para[:1000]).sentiment.polarity
                            if p_score > 0.05:
                                dist["positive"] += 1
                            elif p_score < -0.05:
                                dist["negative"] += 1
                            else:
                                dist["neutral"] += 1
                        except Exception:
                            dist["neutral"] += 1
                else:
                    # Fallback: use overall polarity to estimate distribution
                    if polarity > 0.05:
                        dist = {"positive": 3, "neutral": 1, "negative": 0}
                    elif polarity < -0.05:
                        dist = {"positive": 0, "neutral": 1, "negative": 3}
                    else:
                        dist = {"positive": 1, "neutral": 3, "negative": 1}
                
                response_data['sentiment'] = {
                    "sentiment_distribution": dist,
                    "overall_polarity": round(polarity, 3),
                    "items_count": max(sum(dist.values()), 1),
                    "is_predicted": False
                }
            else:
                # Fallback: Analyze title and ministry if no content
                title = response_data.get('title', '')
                ministry = response_data.get('ministry', '')
                combined_text = f"{title} {ministry}"
                
                try:
                    from textblob import TextBlob
                    polarity = TextBlob(combined_text).sentiment.polarity
                    
                    # Mock a distribution based on title polarity
                    if polarity > 0.05:
                        dist = {"positive": 2, "neutral": 3, "negative": 0}
                    elif polarity < -0.05:
                        dist = {"positive": 0, "neutral": 3, "negative": 2}
                    else:
                        # Default to slightly positive/neutral for legislative titles
                        dist = {"positive": 1, "neutral": 4, "negative": 0}
                    
                    response_data['sentiment'] = {
                        "sentiment_distribution": dist,
                        "overall_polarity": round(polarity, 3),
                        "items_count": sum(dist.values()),
                        "is_predicted": True
                    }
                except Exception:
                    pass
        except Exception as e:
            print(f"[Sentiment] Error: {e}")
        
        # --- 2. Timeline (built from bill metadata) ---
        try:
            timeline_events = []
            
            bill_title = response_data.get('title', '')
            bill_ministry = response_data.get('ministry', '')
            bill_status = response_data.get('status', '')
            intro_date = response_data.get('introduction_date')
            
            if intro_date:
                timeline_events.append({
                    "date": intro_date,
                    "event": "introduced",
                    "title": f"Bill Introduced in Parliament",
                    "notes": f"{bill_title} was introduced by the Ministry of {bill_ministry}." if bill_ministry else f"{bill_title} was introduced in Parliament.",
                    "source": "PRS India"
                })
            
            # Add status-based events
            if bill_status:
                status_lower = bill_status.lower()
                if 'passed' in status_lower:
                    # Estimate passed date as ~30 days after introduction
                    if intro_date:
                        try:
                            from datetime import timedelta
                            intro_dt = datetime.fromisoformat(intro_date.replace('Z', '+00:00'))
                            passed_dt = intro_dt + timedelta(days=30)
                            timeline_events.append({
                                "date": passed_dt.isoformat(),
                                "event": "passed",
                                "title": "Bill Passed by Parliament",
                                "notes": f"The bill was passed and is now enacted as law.",
                                "source": "PRS India"
                            })
                        except Exception:
                            pass
                elif 'withdrawn' in status_lower:
                    timeline_events.append({
                        "date": datetime.utcnow().isoformat(),
                        "event": "controversy",
                        "title": "Bill Withdrawn",
                        "notes": "The bill was withdrawn from consideration.",
                        "source": "PRS India"
                    })
                elif 'pending' in status_lower or 'referred' in status_lower:
                    timeline_events.append({
                        "date": datetime.utcnow().isoformat(),
                        "event": "update",
                        "title": f"Status: {bill_status}",
                        "notes": "The bill is currently under review by the standing committee.",
                        "source": "PRS India"
                    })
                elif 'infructuous' in status_lower or 'lapsed' in status_lower:
                    timeline_events.append({
                        "date": datetime.utcnow().isoformat(),
                        "event": "controversy",
                        "title": f"Bill Lapsed / Infructuous",
                        "notes": f"The bill was marked as {bill_status}.",
                        "source": "PRS India"
                    })
            
            if timeline_events:
                response_data['timeline'] = {"events": timeline_events}
        except Exception as e:
            print(f"[Timeline] Error: {e}")
        
        # --- 3. Linked News (Google News search links) ---
        try:
            bill_title = response_data.get('title', '')
            bill_ministry = response_data.get('ministry', '')
            
            if bill_title:
                # Build news search items from bill metadata
                import urllib.parse
                
                # Create meaningful news search queries
                short_title = bill_title.replace('The ', '').replace(' Bill', '').strip()
                news_items = []
                
                news_items.append({
                    "title": f"{bill_title} - Parliamentary Coverage",
                    "source": "Google News",
                    "url": f"https://news.google.com/search?q={urllib.parse.quote(bill_title + ' India parliament')}",
                    "published_date": response_data.get('introduction_date', datetime.utcnow().isoformat())
                })
                
                if bill_ministry:
                    news_items.append({
                        "title": f"Ministry of {bill_ministry} - Latest Legislative Updates",
                        "source": "Google News",
                        "url": f"https://news.google.com/search?q={urllib.parse.quote('Ministry of ' + bill_ministry + ' bill India')}",
                        "published_date": response_data.get('introduction_date', datetime.utcnow().isoformat())
                    })
                
                news_items.append({
                    "title": f"{short_title} - Public Reaction & Analysis",
                    "source": "Google News",
                    "url": f"https://news.google.com/search?q={urllib.parse.quote(short_title + ' India analysis')}",
                    "published_date": response_data.get('introduction_date', datetime.utcnow().isoformat())
                })
                
                response_data['linked_news'] = {
                    "news_items": news_items
                }
        except Exception as e:
            print(f"[Linked News] Error: {e}")
        
        # --- Final Response ---
        return jsonify({
            'success': True,
            'bill': response_data,
            'source': content.get('source', 'database'),
            'content_status': 'available' if not content_error else 'unavailable',
            'content_error': content_error
        }), 200
    
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@api.route('/bills', methods=['GET'])
def list_bills():
    """
    List all bills with pagination
    Query params: page, per_page, ministry, status
    """
    page = max(1, request.args.get('page', 1, type=int) or 1)
    per_page = min(max(1, request.args.get('per_page', 20, type=int) or 20), 200)
    ministry = request.args.get('ministry')
    status = request.args.get('status')
    
    try:
        query = Bill.query

        if ministry:
            import re as _re
            min_norm = _re.sub(r'^ministry\s+of\s+', '', ministry.strip(), flags=_re.IGNORECASE)
            query = query.filter(Bill.ministry.ilike(f'%{min_norm}%'))
        if status:
            query = query.filter(Bill.status.ilike(f'%{status.strip()}%'))
        
        # Sort by introduction date to show newest bills first, then fallback to scraped date
        paginated = query.order_by(
            Bill.introduction_date.desc().nulls_last(),
            Bill.date_scraped.desc()
        ).paginate(
            page=page, 
            per_page=per_page,
            error_out=False
        )
        
        return jsonify({
            'success': True,
            'page': page,
            'per_page': per_page,
            'total': paginated.total,
            'pages': paginated.pages,
            'bills': [bill.to_dict() for bill in paginated.items]
        }), 200
    
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@api.route('/bills/<bill_id>/summary', methods=['GET'])
def get_bill_summary(bill_id):
    """
    Get AI-generated summary for a bill
    Auto-generates if not exists
    """
    try:
        from flask import current_app
        summary_data = db_service.get_or_generate_bill_summary(bill_id, current_app)
        
        if 'error' in summary_data:
            return jsonify({'success': False, 'error': summary_data['error']}), 404
        
        return jsonify({
            'success': True,
            'summary': summary_data
        }), 200
    
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


# ============================================================================
# USER MANAGEMENT
# ============================================================================

@api.route('/users/register', methods=['POST'])
def register_user():
    """
    Register new user
    Body: email, username, password, full_name (optional)
    """
    rl_err = _enforce_rate_limit('auth_register', max_calls=20, window_s=60)
    if rl_err is not None:
        return rl_err
    data = request.get_json(silent=True) or {}

    required_fields = ['email', 'username', 'password']
    if not all(data.get(field) for field in required_fields):
        return jsonify({'error': 'Missing required fields'}), 400
    
    try:
        from flask import current_app
        result = db_service.create_user(
            email=data['email'],
            username=data['username'],
            password=data['password'],
            full_name=data.get('full_name'),
            app=current_app
        )

        if 'error' in result:
            err_code = result.pop('status', 400)
            return jsonify(result), err_code

        user_obj = User.query.get(result['user']['id'])
        if user_obj:
            token = _issue_auth_token(user_obj)
            result['token'] = token
        return jsonify(result), 201

    except Exception as e:
        return jsonify({'error': str(e)}), 500


@api.route('/users/login', methods=['POST'])
def login_user():
    """
    Sign in an existing user (signed token portal auth).

    Body: email, password
    Verifies the werkzeug password hash on the User row and returns the user
    dict plus a signed auth token.
    """
    rl_err = _enforce_rate_limit('auth_login', max_calls=20, window_s=60)
    if rl_err is not None:
        return rl_err
    data = request.get_json(silent=True) or {}
    email = (data.get('email') or '').strip()
    password = data.get('password') or ''
    if not email or not password:
        return jsonify({'error': 'Email and password are required'}), 400

    user = User.query.filter(func.lower(User.email) == email.lower()).first()
    if not user or not user.check_password(password):
        return jsonify({'error': 'Invalid email or password'}), 401

    user.last_login = datetime.utcnow()
    db.session.commit()

    token = _issue_auth_token(user)
    return jsonify({'success': True, 'user': user.to_dict(), 'token': token}), 200


@api.route('/users/<int:user_id>', methods=['GET', 'PUT', 'PATCH'])
def get_user(user_id):
    """Get or update authenticated user's own permitted profile details."""
    _owner, err = _require_user_ownership(user_id)
    if err is not None:
        return err
    try:
        user = User.query.get(user_id)
        if not user:
            return jsonify({'error': 'User not found'}), 404

        if request.method == 'GET':
            return jsonify({
                'success': True,
                'user': user.to_dict()
            }), 200

        data = request.get_json(silent=True) or {}
        if 'is_admin' in data and bool(data.get('is_admin')) != bool(user.is_admin):
            return jsonify({'success': False, 'error': 'Forbidden: cannot modify admin privileges'}), 403

        if 'full_name' in data:
            fn = (data.get('full_name') or '').strip()
            if len(fn) > 200:
                return jsonify({'success': False, 'error': 'Full name must be 200 characters or fewer.'}), 400
            user.full_name = fn

        if 'username' in data:
            uname = (data.get('username') or '').strip()
            if len(uname) < 3 or len(uname) > 80:
                return jsonify({'success': False, 'error': 'Username must be between 3 and 80 characters.'}), 400
            dup = User.query.filter(func.lower(User.username) == uname.lower(), User.id != user.id).first()
            if dup is not None:
                return jsonify({'success': False, 'error': 'Username already taken.'}), 409
            user.username = uname

        db.session.commit()
        return jsonify({
            'success': True,
            'message': 'Profile updated',
            'user': user.to_dict()
        }), 200

    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 500


@api.route('/users/<int:user_id>/analytics', methods=['GET'])
def get_user_analytics_route(user_id):
    """Get authenticated user's own behavior analytics"""
    _owner, err = _require_user_ownership(user_id)
    if err is not None:
        return err
    try:
        from flask import current_app
        analytics = db_service.get_user_analytics(user_id, current_app)

        if 'error' in analytics:
            return jsonify(analytics), 404

        return jsonify({
            'success': True,
            'analytics': analytics
        }), 200

    except Exception as e:
        return jsonify({'error': str(e)}), 500


# ============================================================================
# USER FAVORITES
# ============================================================================

@api.route('/users/<int:user_id>/favorites', methods=['GET'])
def get_favorites(user_id):
    """Get authenticated user's own favorite bills"""
    _owner, err = _require_user_ownership(user_id)
    if err is not None:
        return err
    try:
        favorites = UserFavorite.query.filter_by(user_id=user_id).all()

        results = []
        for fav in favorites:
            bill = Bill.query.get(fav.bill_id)
            if bill:
                results.append({
                    'favorite_id': fav.id,
                    'bill': bill.to_dict(),
                    'notes': fav.notes,
                    'added_at': fav.added_at.isoformat()
                })

        return jsonify({
            'success': True,
            'count': len(results),
            'favorites': results
        }), 200

    except Exception as e:
        return jsonify({'error': str(e)}), 500


@api.route('/users/<int:user_id>/favorites', methods=['POST'])
def add_favorite_route(user_id):
    """
    Add bill to authenticated user's favorites
    Body: bill_id, notes (optional)
    """
    _owner, err = _require_user_ownership(user_id)
    if err is not None:
        return err
    data = request.get_json(silent=True) or {}

    if 'bill_id' not in data or data['bill_id'] is None:
        return jsonify({'error': 'bill_id is required'}), 400

    try:
        from flask import current_app
        result = db_service.add_favorite(
            user_id=user_id,
            bill_id=data['bill_id'],
            notes=data.get('notes'),
            app=current_app
        )

        if 'error' in result:
            err_code = result.pop('status', 400)
            return jsonify(result), err_code

        return jsonify(result), 201

    except Exception as e:
        return jsonify({'error': str(e)}), 500


@api.route('/favorites/<int:favorite_id>', methods=['DELETE'])
def remove_favorite(favorite_id):
    """Remove bill from authenticated owner's favorites"""
    auth_user, err = _require_authenticated_user()
    if err is not None:
        return err
    try:
        favorite = UserFavorite.query.get(favorite_id)
        if not favorite:
            return jsonify({'error': 'Favorite not found'}), 404
        if favorite.user_id != auth_user.id:
            return jsonify({'success': False, 'error': 'Forbidden: cannot delete another user\'s favorite'}), 403

        db.session.delete(favorite)
        db.session.commit()

        return jsonify({
            'success': True,
            'message': 'Favorite removed'
        }), 200

    except Exception as e:
        return jsonify({'error': str(e)}), 500


# ============================================================================
# BIG DATA ANALYTICS
# ============================================================================

@api.route('/analytics/trending', methods=['GET'])
def get_trending():
    """
    Get trending searches
    Query params: days, limit
    """
    days = min(max(1, request.args.get('days', 7, type=int) or 7), 365)
    limit = min(max(1, request.args.get('limit', 10, type=int) or 10), 100)
    
    try:
        from flask import current_app
        trending = db_service.get_trending_searches(current_app, days=days, limit=limit)
        
        return jsonify({
            'success': True,
            'period_days': days,
            'count': len(trending),
            'trending': trending
        }), 200
    
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@api.route('/analytics/ministry', methods=['GET'])
def get_ministry_analytics_route():
    """Get bill distribution by ministry"""
    try:
        from flask import current_app
        ministry_stats = db_service.get_ministry_analytics(current_app)
        
        return jsonify({
            'success': True,
            'count': len(ministry_stats),
            'ministries': ministry_stats
        }), 200
    
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@api.route('/analytics/heatmap', methods=['GET'])
def get_heatmap():
    """
    Get reading activity heatmap
    Query params: days
    """
    days = min(max(1, request.args.get('days', 30, type=int) or 30), 365)
    
    try:
        from flask import current_app
        heatmap = db_service.get_reading_heatmap(current_app, days=days)
        
        return jsonify({
            'success': True,
            'period_days': days,
            'data': heatmap
        }), 200
    
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@api.route('/analytics/stats', methods=['GET'])
def get_stats():
    """Get overall database statistics"""
    try:
        from flask import current_app
        stats = db_service.get_database_stats(current_app)
        
        return jsonify({
            'success': True,
            'stats': stats
        }), 200
    
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# ============================================================================
# ADMIN / MAINTENANCE
# ============================================================================

@api.route('/admin/index-all-bills', methods=['POST'])
def index_all_bills():
    """
    Index ALL bills from PRS (admin-only maintenance operation).
    """
    _admin, err = _require_admin()
    if err is not None:
        return err
    if os.environ.get('VIDHANAI_DEMO_MODE', '0') == '1':
        return jsonify({
            'success': False,
            'error': 'ChromaDB vector reindexing is disabled in demo mode (VIDHANAI_DEMO_MODE=1).',
        }), 503
    try:
        from flask import current_app
        result = db_service.index_all_prs_bills(current_app)
        
        return jsonify({
            'success': True,
            'message': 'Successfully indexed all PRS bills',
            'details': result
        }), 200
    
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@api.route('/admin/ingest', methods=['POST'])
def trigger_manual_ingestion():
    """Admin-only manual trigger for Sansad / PRS parliamentary bill ingestion."""
    _admin, err = _require_admin()
    if err is not None:
        return err
    try:
        from services.ingestion_service import run_parliamentary_ingestion

        data = request.get_json(silent=True) or {}
        source = (data.get('source') or 'sansad').strip().lower()
        if source not in ('sansad', 'prs', 'sansad+prs'):
            return jsonify({'error': "source must be 'sansad', 'prs', or 'sansad+prs'"}), 400

        bill_year = data.get('bill_year')
        if bill_year is not None:
            bill_year = int(bill_year)

        limit = int(data.get('limit', 25))
        limit = max(1, min(limit, 100))

        result = run_parliamentary_ingestion(
            source=source,
            trigger_type='manual',
            bill_year=bill_year,
            house=(data.get('house') or '').strip(),
            bill_type=(data.get('bill_type') or '').strip() or None,
            limit=limit,
            download_pdfs=bool(data.get('download_pdfs', True)),
            index_vectors=bool(data.get('index_vectors', False)),
            use_llm=bool(data.get('use_llm', False)),
        )
        status_code = 409 if result.get('skipped') else (200 if result.get('success') else 500)
        return jsonify(result), status_code
    except Exception as exc:
        return jsonify({'success': False, 'error': str(exc)}), 500


@api.route('/admin/ingestion/status', methods=['GET'])
@api.route('/ingestion/status', methods=['GET'])
def ingestion_status():
    """Admin-only ingestion status summary and scheduler state."""
    _admin, err = _require_admin()
    if err is not None:
        return err
    try:
        running = IngestionRun.query.filter_by(status='running').order_by(IngestionRun.started_at.desc()).first()
        latest = IngestionRun.query.order_by(IngestionRun.started_at.desc()).first()
        pending_reviews = BillMatchReview.query.filter_by(status='pending').count()
        total_bills = Bill.query.count()
        total_versions = BillVersion.query.count()

        scheduler_info = {'enabled': False, 'running': False, 'jobs': []}
        try:
            import scheduler as sched_mod
            scheduler_info = sched_mod.get_scheduler_status()
        except Exception:
            pass

        return jsonify({
            'success': True,
            'is_running': running is not None,
            'active_run': running.to_dict() if running else None,
            'latest_run': latest.to_dict() if latest else None,
            'counts': {
                'bills': total_bills,
                'versions': total_versions,
                'pending_match_reviews': pending_reviews,
            },
            'scheduler': scheduler_info,
        }), 200
    except Exception as exc:
        return jsonify({'success': False, 'error': str(exc)}), 500


@api.route('/admin/ingestion/history', methods=['GET'])
@api.route('/ingestion/history', methods=['GET'])
def ingestion_history():
    """Admin-only list of historical parliamentary ingestion runs."""
    _admin, err = _require_admin()
    if err is not None:
        return err
    try:
        limit = max(1, min(request.args.get('limit', 25, type=int), 100))
        runs = IngestionRun.query.order_by(IngestionRun.started_at.desc()).limit(limit).all()
        return jsonify({
            'success': True,
            'count': len(runs),
            'runs': [r.to_dict() for r in runs],
        }), 200
    except Exception as exc:
        return jsonify({'success': False, 'error': str(exc)}), 500


@api.route('/admin/match-reviews', methods=['GET'])
def list_match_reviews():
    """Admin-only list of ambiguous bill matches flagged for manual review."""
    _admin, err = _require_admin()
    if err is not None:
        return err
    try:
        status_filter = (request.args.get('status') or 'pending').strip()
        q = BillMatchReview.query
        if status_filter != 'all':
            q = q.filter_by(status=status_filter)
        reviews = q.order_by(BillMatchReview.created_at.desc()).limit(100).all()
        return jsonify({
            'success': True,
            'count': len(reviews),
            'reviews': [r.to_dict() for r in reviews],
        }), 200
    except Exception as exc:
        return jsonify({'success': False, 'error': str(exc)}), 500


@api.route('/admin/match-reviews/<int:review_id>/resolve', methods=['POST'])
def resolve_match_review(review_id: int):
    """Admin-only resolution for an ambiguous bill match review item."""
    _admin, err = _require_admin()
    if err is not None:
        return err
    try:
        review = BillMatchReview.query.get(review_id)
        if not review:
            return jsonify({'error': 'Match review not found'}), 404
        data = request.get_json(silent=True) or {}
        raw_action = (data.get('status') or data.get('action') or '').strip().lower()
        aliases = {
            'approve': 'approved_merge',
            'approved': 'approved_merge',
            'reject': 'ignored',
            'rejected': 'ignored',
        }
        action = aliases.get(raw_action, raw_action)
        if action not in ('approved_merge', 'created_new', 'ignored'):
            return jsonify({'error': "status must be 'approved_merge', 'created_new', or 'ignored'"}), 400
        review.status = action
        review.resolved_at = datetime.utcnow()
        db.session.commit()
        return jsonify({'success': True, 'review': review.to_dict()}), 200
    except Exception as exc:
        return jsonify({'success': False, 'error': str(exc)}), 500


# ============================================================================
# READING HISTORY
# ============================================================================

@api.route('/users/<int:user_id>/history', methods=['GET'])
def get_reading_history(user_id):
    """
    Get authenticated user's reading history
    Query params: limit
    """
    _owner, err = _require_user_ownership(user_id)
    if err is not None:
        return err
    limit = min(max(1, request.args.get('limit', 50, type=int) or 50), 200)

    try:
        history = UserReadingHistory.query.filter_by(
            user_id=user_id
        ).order_by(
            UserReadingHistory.viewed_at.desc()
        ).limit(limit).all()

        results = []
        for record in history:
            bill = Bill.query.get(record.bill_id)
            if bill:
                results.append({
                    'bill': bill.to_dict(),
                    'viewed_at': record.viewed_at.isoformat(),
                    'time_spent_seconds': record.time_spent_seconds,
                    'scroll_depth_percent': record.scroll_depth_percent,
                    'source': record.source
                })

        return jsonify({
            'success': True,
            'count': len(results),
            'history': results
        }), 200

    except Exception as e:
        return jsonify({'error': str(e)}), 500


@api.route('/users/<int:user_id>/history/<int:bill_id>', methods=['PUT'])
def update_reading_time(user_id, bill_id):
    """
    Update reading time/scroll depth for authenticated user
    Body: time_spent_seconds, scroll_depth_percent
    """
    _owner, err = _require_user_ownership(user_id)
    if err is not None:
        return err
    data = request.get_json(silent=True) or {}

    try:
        # Find most recent reading record
        record = UserReadingHistory.query.filter_by(
            user_id=user_id,
            bill_id=bill_id
        ).order_by(
            UserReadingHistory.viewed_at.desc()
        ).first()

        if record:
            if 'time_spent_seconds' in data:
                record.time_spent_seconds = data['time_spent_seconds']
            if 'scroll_depth_percent' in data:
                record.scroll_depth_percent = data['scroll_depth_percent']

            db.session.commit()

            return jsonify({
                'success': True,
                'message': 'Reading metrics updated'
            }), 200
        else:
            return jsonify({'error': 'Reading record not found'}), 404

    except Exception as e:
        return jsonify({'error': str(e)}), 500


# ============================================================================
# SEARCH HISTORY
# ============================================================================

@api.route('/users/<int:user_id>/searches', methods=['GET'])
def get_search_history(user_id):
    """
    Get authenticated user's search history
    Query params: limit
    """
    _owner, err = _require_user_ownership(user_id)
    if err is not None:
        return err
    limit = min(max(1, request.args.get('limit', 50, type=int) or 50), 200)

    try:
        searches = SearchHistory.query.filter_by(
            user_id=user_id
        ).order_by(
            SearchHistory.timestamp.desc()
        ).limit(limit).all()

        return jsonify({
            'success': True,
            'count': len(searches),
            'searches': [
                {
                    'keyword': s.keyword,
                    'results_count': s.results_count,
                    'timestamp': s.timestamp.isoformat()
                }
                for s in searches
            ]
        }), 200

    except Exception as e:
        return jsonify({'error': str(e)}), 500


# ============================================================================
# SUBSCRIPTIONS & NOTIFICATIONS (N8N Integration)
# ============================================================================

def _resolve_bill_ref(bill_ref):
    """Resolve a numeric Bill.id or string slug Bill.bill_id to a Bill row."""
    if bill_ref is None:
        return None
    ref_str = str(bill_ref).strip()
    if not ref_str:
        return None
    if ref_str.isdigit():
        bill = Bill.query.get(int(ref_str))
        if bill is not None:
            return bill
    return Bill.query.filter_by(bill_id=ref_str).first()


def _dedupe_str_list(items):
    """Case-insensitive order-preserving deduplication for string lists."""
    seen = set()
    out = []
    for item in (items or []):
        val = str(item).strip()
        if not val:
            continue
        key = val.lower()
        if key not in seen:
            seen.add(key)
            out.append(val)
    return out


@api.route('/subscribe', methods=['POST'])
def subscribe():
    """
    User subscribes to bill alerts
    Body: {
        "email": "user@example.com",
        "specific_bills": [5, "some-slug"],
        "keywords": ["animal", "tax", "gaming"],
        "ministries": ["Finance"],
        "email_frequency": "instant",
        "replace_bills": false,
        "replace_topics": false,
        "retry_pending": false
    }
    """
    try:
        auth_user = _get_authenticated_user()
        if not auth_user:
            return jsonify({'error': 'Authentication required. Please sign in to manage subscriptions.'}), 401

        data = request.get_json(silent=True) or {}

        requested_email = (data.get('email') or auth_user.email or '').strip()
        if requested_email.lower() != auth_user.email.strip().lower():
            return jsonify({'error': 'Forbidden: you can only manage subscriptions for your own account email.'}), 403
        email = auth_user.email.strip()

        incoming_bills_raw = data.get('specific_bills') if isinstance(data.get('specific_bills'), list) else []
        incoming_bill_objs = []
        seen_incoming_ids = set()
        for bill_ref in incoming_bills_raw:
            b = _resolve_bill_ref(bill_ref)
            if b is not None and b.id not in seen_incoming_ids:
                seen_incoming_ids.add(b.id)
                incoming_bill_objs.append(b)

        remove_bills_raw = data.get('remove_bills') if isinstance(data.get('remove_bills'), list) else []
        remove_bill_ids = set()
        for bill_ref in remove_bills_raw:
            b = _resolve_bill_ref(bill_ref)
            if b is not None:
                remove_bill_ids.add(b.id)

        replace_bills = bool(data.get('replace_bills', False))
        replace_topics = bool(data.get('replace_topics', False))
        retry_pending = bool(data.get('retry_pending', False))
        valid_freqs = {'instant', 'daily', 'weekly'}
        incoming_freq = data.get('email_frequency')
        if incoming_freq is not None and incoming_freq not in valid_freqs:
            return jsonify({'error': f"Invalid email_frequency '{incoming_freq}'. Choose instant, daily, or weekly."}), 400

        # Check if subscription already exists (case-insensitive)
        existing = UserSubscription.query.filter(
            func.lower(UserSubscription.email) == email.lower()
        ).first()

        if existing:
            # Resolve previously tracked bills to canonical integer Bill.id values
            # so subscribing to another bill preserves all existing bills without
            # losing items or creating slug-vs-id duplicates.
            prev_bills = []
            prev_bill_ids = set()
            for bill_ref in (existing.specific_bills or []):
                b = _resolve_bill_ref(bill_ref)
                if b is not None and b.id not in prev_bill_ids:
                    prev_bill_ids.add(b.id)
                    prev_bills.append(b.id)

            if replace_bills:
                merged_bills = [b.id for b in incoming_bill_objs if b.id not in remove_bill_ids]
            else:
                merged_bills = [bid for bid in prev_bills if bid not in remove_bill_ids]
                kept_ids = set(merged_bills)
                for b in incoming_bill_objs:
                    if b.id not in remove_bill_ids and b.id not in kept_ids:
                        merged_bills.append(b.id)
                        kept_ids.add(b.id)

            existing.specific_bills = merged_bills

            # Preserve existing keywords/ministries unless explicitly changed.
            if replace_topics:
                if 'keywords' in data and isinstance(data.get('keywords'), list):
                    existing.keywords = _dedupe_str_list(data.get('keywords'))
                if 'ministries' in data and isinstance(data.get('ministries'), list):
                    existing.ministries = _dedupe_str_list(data.get('ministries'))
            else:
                if isinstance(data.get('keywords'), list) and len(data.get('keywords')) > 0:
                    existing.keywords = _dedupe_str_list((existing.keywords or []) + data.get('keywords'))
                if isinstance(data.get('ministries'), list) and len(data.get('ministries')) > 0:
                    existing.ministries = _dedupe_str_list((existing.ministries or []) + data.get('ministries'))

            if incoming_freq in valid_freqs:
                existing.email_frequency = incoming_freq
            existing.is_active = True
            existing.updated_at = datetime.utcnow()
            db.session.commit()

            # Build welcome alerts ONLY for bills without an already-delivered
            # (or already-queued unless retry_pending=True) welcome notification row.
            welcome_alerts = []
            already_tracked_count = 0
            pending_notifications_count = 0
            try:
                for b in incoming_bill_objs:
                    if b.id in remove_bill_ids:
                        continue
                    welcome_key = f"sub:{existing.id}:bill:{b.id}:welcome"
                    existing_notif = (
                        BillNotification.query
                        .filter_by(subscription_id=existing.id, bill_id=b.id)
                        .filter(BillNotification.notification_type == 'welcome')
                        .first()
                    ) or BillNotification.query.filter_by(idempotency_key=welcome_key).first()

                    if existing_notif is not None:
                        if existing_notif.email_sent:
                            already_tracked_count += 1
                            continue
                        pending_notifications_count += 1
                        if not retry_pending:
                            continue  # do not auto-resend on duplicate subscribe
                        summary_text = existing_notif.summary_sent
                        if not summary_text:
                            summary_data = db_service.get_or_generate_bill_summary(b.id, current_app)
                            summary_text = summary_data.get('summary', 'Summary not available')
                            existing_notif.summary_sent = summary_text
                            db.session.commit()
                        welcome_alerts.append({
                            'notification_id': existing_notif.id,
                            'email': existing.email,
                            'bill_id': b.id,
                            'bill_title': b.title,
                            'bill_ministry': b.ministry,
                            'bill_status': b.status,
                            'bill_url': b.url,
                            'matched_keywords': existing_notif.matched_keywords or ["Explicit Request"],
                            'summary': summary_text,
                            'subscription_id': existing.id,
                            'already_queued': True,
                        })
                        continue

                    summary_data = db_service.get_or_generate_bill_summary(b.id, current_app)
                    summary_text = summary_data.get('summary', 'Summary not available')
                    notification = BillNotification(
                        subscription_id=existing.id,
                        bill_id=b.id,
                        notification_type='welcome',
                        matched_keywords=["Explicit Request"],
                        summary_sent=summary_text,
                        bill_status=b.status,
                        delivery_status='pending',
                        idempotency_key=welcome_key,
                    )
                    db.session.add(notification)
                    db.session.flush()
                    pending_notifications_count += 1
                    welcome_alerts.append({
                        'notification_id': notification.id,
                        'email': existing.email,
                        'bill_id': b.id,
                        'bill_title': b.title,
                        'bill_ministry': b.ministry,
                        'bill_status': b.status,
                        'bill_url': b.url,
                        'matched_keywords': ["Explicit Request"],
                        'summary': summary_text,
                        'subscription_id': existing.id,
                    })
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                print(f"[WARN] update-branch welcome alerts failed: {e}")

            # Include recent_matches for topic-only updates (when no specific bill
            # alerts were queued and keywords/ministries are set).
            recent_matches = []
            try:
                if not incoming_bill_objs and (existing.keywords or existing.ministries):
                    kws = [k.lower() for k in (existing.keywords or [])]
                    mins = [m.lower() for m in (existing.ministries or [])]
                    recent_bills = Bill.query.order_by(
                        Bill.introduction_date.desc().nulls_last(),
                        Bill.date_scraped.desc()
                    ).limit(200).all()
                    for b in recent_bills:
                        text = f"{b.title} {b.ministry or ''}".lower()
                        if any(k in text for k in kws) or any(m in (b.ministry or '').lower() for m in mins):
                            recent_matches.append({
                                'bill_id': b.bill_id,
                                'title': b.title,
                                'ministry': b.ministry,
                                'status': b.status,
                                'introduction_date': b.introduction_date.isoformat() if b.introduction_date else None,
                                'url': b.url,
                            })
                            if len(recent_matches) >= 3:
                                break
            except Exception as e:
                print(f"[WARN] recent_matches failed: {e}")

            return jsonify({
                'success': True,
                'message': 'Subscription updated',
                'subscription': existing.to_dict(),
                'welcome_alerts_count': len(welcome_alerts),
                'welcome_alerts': welcome_alerts,
                'recent_matches': recent_matches,
                'already_tracked_count': already_tracked_count,
                'pending_notifications_count': pending_notifications_count,
            }), 200
        else:
            # Create new subscription (store canonical Bill.id integers)
            canonical_bills = [b.id for b in incoming_bill_objs if b.id not in remove_bill_ids]
            kw_list = _dedupe_str_list(data.get('keywords', []))
            min_list = _dedupe_str_list(data.get('ministries', []))
            if not canonical_bills and not kw_list and not min_list:
                return jsonify({'error': 'Select at least one bill, keyword, or ministry to subscribe.'}), 400

            subscription = UserSubscription(
                email=email,
                specific_bills=canonical_bills,
                keywords=kw_list,
                ministries=min_list,
                email_frequency=incoming_freq if incoming_freq in valid_freqs else 'instant'
            )
            db.session.add(subscription)
            db.session.commit()
            
            # Generate welcome alerts ONLY for specifically requested bills
            welcome_alerts = []
            try:
                if incoming_bill_objs:
                    print(f"[WELCOME] Generating welcome alerts for specific bills: {canonical_bills}")
                    for bill in incoming_bill_objs:
                        if bill.id in remove_bill_ids:
                            continue
                        welcome_key = f"sub:{subscription.id}:bill:{bill.id}:welcome"
                        existing_notif = BillNotification.query.filter_by(idempotency_key=welcome_key).first()
                        
                        if not existing_notif:
                            summary_data = db_service.get_or_generate_bill_summary(bill.id, current_app)
                            summary_text = summary_data.get('summary', 'Summary not available')
                            
                            notification = BillNotification(
                                subscription_id=subscription.id,
                                bill_id=bill.id,
                                notification_type='welcome',
                                matched_keywords=["Explicit Request"],
                                summary_sent=summary_text,
                                bill_status=bill.status,
                                delivery_status='pending',
                                idempotency_key=welcome_key,
                            )
                            db.session.add(notification)
                            db.session.flush()
                            
                            welcome_alerts.append({
                                'notification_id': notification.id,
                                'email': subscription.email,
                                'bill_id': bill.id,
                                'bill_title': bill.title,
                                'bill_ministry': bill.ministry,
                                'bill_status': bill.status,
                                'bill_url': bill.url,
                                'matched_keywords': ["Explicit Request"],
                                'summary': summary_text,
                                'subscription_id': subscription.id
                            })
                
                db.session.commit()
                print(f"[OK] Generated {len(welcome_alerts)} welcome alerts")
                
            except Exception as e:
                db.session.rollback()
                print(f"[WARN] Error generating welcome alerts: {e}")
                import traceback
                print(traceback.format_exc())
            
            # For category subscriptions (keywords/ministries only), attach up to
            # 3 recent matching bills so the welcome email has live examples.
            recent_matches = []
            try:
                if not subscription.specific_bills and (subscription.keywords or subscription.ministries):
                    kws = [k.lower() for k in (subscription.keywords or [])]
                    mins = [m.lower() for m in (subscription.ministries or [])]
                    recent_bills = Bill.query.order_by(
                        Bill.introduction_date.desc().nulls_last(),
                        Bill.date_scraped.desc()
                    ).limit(200).all()
                    for b in recent_bills:
                        text = f"{b.title} {b.ministry or ''}".lower()
                        if any(k in text for k in kws) or any(m in (b.ministry or '').lower() for m in mins):
                            recent_matches.append({
                                'bill_id': b.bill_id,
                                'title': b.title,
                                'ministry': b.ministry,
                                'status': b.status,
                                'introduction_date': b.introduction_date.isoformat() if b.introduction_date else None,
                                'url': b.url,
                            })
                            if len(recent_matches) >= 3:
                                break
            except Exception as e:
                print(f"[WARN] recent_matches failed: {e}")

            return jsonify({
                'success': True,
                'message': 'Subscribed successfully',
                'subscription': subscription.to_dict(),
                'welcome_alerts_count': len(welcome_alerts),
                'welcome_alerts': welcome_alerts,  # n8n: send these as welcome emails
                'recent_matches': recent_matches,  # n8n: category subs — recent examples
                'already_tracked_count': 0,
                'pending_notifications_count': len(welcome_alerts),
            }), 201
    
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 500


@api.route('/unsubscribe', methods=['POST'])
def unsubscribe():
    """
    Unsubscribe authenticated user from alerts (or untrack a specific bill if
    ``bill_id`` is provided). Never relies on unauthenticated email.
    """
    try:
        auth_user = _get_authenticated_user()
        if not auth_user:
            return jsonify({'error': 'Authentication required to unsubscribe.'}), 401

        data = request.get_json(silent=True) or {}
        requested_email = (data.get('email') or auth_user.email or '').strip()
        if requested_email.lower() != auth_user.email.strip().lower():
            return jsonify({'error': 'Forbidden: you can only unsubscribe your own account.'}), 403

        subscription = UserSubscription.query.filter(
            func.lower(UserSubscription.email) == auth_user.email.strip().lower()
        ).first()

        if not subscription:
            return jsonify({'error': 'Subscription not found'}), 404

        bill_ref = data.get('bill_id')
        if bill_ref is not None:
            target = _resolve_bill_ref(bill_ref)
            if target is None:
                return jsonify({'error': 'Bill not found'}), 404
            kept = []
            for ref in (subscription.specific_bills or []):
                resolved = _resolve_bill_ref(ref)
                if resolved is not None and resolved.id != target.id:
                    kept.append(resolved.id)
            subscription.specific_bills = kept
            subscription.updated_at = datetime.utcnow()
            db.session.commit()
            return jsonify({
                'success': True,
                'message': f'Stopped tracking "{target.title}"',
                'subscription': subscription.to_dict(),
            }), 200

        subscription.is_active = False
        subscription.updated_at = datetime.utcnow()
        db.session.commit()

        return jsonify({
            'success': True,
            'message': 'Unsubscribed successfully',
            'subscription': subscription.to_dict(),
        }), 200

    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 500


def _notification_period_key(freq: str, dt: datetime) -> str:
    """Return canonical calendar period bucket for daily/weekly idempotency."""
    f = (freq or 'instant').strip().lower()
    if f == 'daily':
        return dt.strftime('%Y-%m-%d')
    if f == 'weekly':
        iso = dt.isocalendar()
        return f"{iso[0]}-W{iso[1]:02d}"
    return dt.isoformat()


def _is_subscription_due(sub: UserSubscription, now: datetime) -> bool:
    """Return True iff the subscription's delivery frequency window allows sending now.

    Enforces BOTH elapsed interval (24h/7d with 10m grace) AND calendar period
    deduplication so daily/weekly subscribers never receive duplicates within the
    same notification period.
    """
    freq = (sub.email_frequency or 'instant').strip().lower()
    if freq == 'instant' or sub.last_notified is None:
        return True
    if _notification_period_key(freq, sub.last_notified) == _notification_period_key(freq, now):
        return False
    elapsed = now - sub.last_notified
    if freq == 'daily':
        return elapsed >= (timedelta(hours=24) - timedelta(minutes=10))
    if freq == 'weekly':
        return elapsed >= (timedelta(days=7) - timedelta(minutes=10))
    return True


def _normalize_bill_text(text: str) -> str:
    return " ".join((text or "").split())


def _detect_bill_amendment(bill: Bill):
    """Detect actual content changes against prior BillVersion via version_service.

    Delegates to record_version_if_changed() so normalized hashes, corrigenda
    guards, comparison_reliable, alignment_warning, and diff_payload are handled
    uniformly without creating duplicate amendment records.
    """
    from models import BillVersion
    from services.amendment_service import classify_legislative_document
    from services.version_service import record_version_if_changed

    current_text = (bill.content.full_text if bill.content else "") or ""
    if not current_text.strip():
        return None
    if classify_legislative_document(current_text) == "corrigenda_errata":
        return None

    latest = (
        BillVersion.query
        .filter_by(bill_id=bill.id)
        .order_by(BillVersion.version_number.desc())
        .first()
    )
    if latest is None:
        return None  # No prior baseline snapshot yet; do not fabricate an amendment

    res = record_version_if_changed(
        bill,
        current_text,
        source_name=bill.source_name or "PRS",
        source_url=bill.official_source_url or bill.url,
        pdf_url=bill.content.pdf_link if bill.content else None,
        document_stage="updated",
        status=bill.status,
        is_official_amendment=False,
        use_llm=False,
    )
    if not res.get("created") or res.get("baseline_created"):
        return None

    analysis = res.get("analysis") or {}
    if not analysis.get("comparison_reliable", True):
        return None
    diff = analysis.get("diff") or {}
    stats = diff.get("stats", {})
    changed = (
        stats.get("added", 0) + stats.get("removed", 0) + stats.get("modified", 0)
        + stats.get("facts_added", 0) + stats.get("facts_removed", 0)
    ) > 0
    if not changed:
        return None

    new_ver = res["version"]
    return {
        'version_number': new_ver.version_number,
        'previous_version': latest.version_number,
        'diff_summary': analysis.get('summary_text', ''),
        'facts_added': diff.get('facts_added', [])[:10],
        'facts_removed': diff.get('facts_removed', [])[:10],
        'stats': stats,
    }


def _slug_part(val: str) -> str:
    import re
    return re.sub(r'[^a-z0-9]+', '-', (val or 'unknown').lower()).strip('-') or 'unknown'


@api.route('/check-new-bills', methods=['POST'])
def check_new_bills():
    """
    Check for new bills, status changes, and verified bill content amendments
    matching active user subscriptions. Preserves historical notification rows,
    groups daily/weekly notifications into digests, and prevents duplicates via
    idempotency keys and period boundaries.
    Protected by shared-secret authentication (n8n) or admin JWT.
    """
    _ok, err = _require_n8n_or_admin()
    if err is not None:
        return err
    try:
        from flask import current_app
        from models import BillVersion

        req_data = request.get_json(silent=True) or {}
        lookback_hours = req_data.get('lookback_hours', 1)
        now = datetime.utcnow()

        subscriptions = UserSubscription.query.filter_by(is_active=True).all()
        if not subscriptions:
            return jsonify({
                'success': True,
                'message': 'No active subscriptions',
                'new_bills_count': 0,
                'alerts_count': 0,
                'queued_by_frequency_count': 0,
                'alerts': []
            }), 200

        cutoff_time = now - timedelta(hours=lookback_hours)
        new_bills = Bill.query.filter(Bill.date_scraped >= cutoff_time).all()

        print(f"[CHECK] Checking {len(new_bills)} new bills against {len(subscriptions)} subscriptions")

        alerts = []
        queued_only_count = 0
        due_map = {sub.id: _is_subscription_due(sub, now) for sub in subscriptions}
        emitted_notif_ids = set()
        summary_cache = {}

        def _get_summary_cached(target_bill):
            if target_bill.id in summary_cache:
                return summary_cache[target_bill.id]
            if target_bill.summary and target_bill.summary.summary:
                summary_cache[target_bill.id] = target_bill.summary.summary
                return summary_cache[target_bill.id]
            db.session.commit()
            summary_data = db_service.get_or_generate_bill_summary(target_bill.id, current_app)
            txt = summary_data.get('summary', 'Summary not available')
            summary_cache[target_bill.id] = txt
            return txt

        def _append_instant_alert(sub, notif, bill, *, alert_type='new_bill', previous_status=None, summary=None):
            if notif.id in emitted_notif_ids:
                return
            emitted_notif_ids.add(notif.id)
            alerts.append({
                'notification_id': notif.id,
                'notification_ids': [notif.id],
                'email': sub.email,
                'email_frequency': sub.email_frequency,
                'bill_id': bill.id,
                'bill_title': bill.title,
                'bill_ministry': bill.ministry,
                'bill_status': bill.status,
                'previous_status': previous_status,
                'bill_url': bill.url,
                'matched_keywords': notif.matched_keywords or [],
                'summary': summary if summary is not None else notif.summary_sent,
                'subscription_id': sub.id,
                'alert_type': alert_type,
                'notification_type': notif.notification_type or alert_type,
            })

        # 1. Newly scraped bills matching keyword/ministry subscriptions
        for bill in new_bills:
            bill_text = ""
            if bill.content:
                bill_text = f"{bill.content.full_text} {str(bill.content.sections)} {str(bill.content.paragraphs)}"

            for sub in subscriptions:
                matches = False
                matched_keywords = []

                if sub.keywords:
                    for keyword in sub.keywords:
                        keyword_lower = keyword.lower()
                        if keyword_lower in bill.title.lower() or \
                           (bill.ministry and keyword_lower in bill.ministry.lower()) or \
                           (bill_text and keyword_lower in bill_text.lower()):
                            matches = True
                            matched_keywords.append(keyword)

                if sub.ministries and bill.ministry:
                    for ministry in sub.ministries:
                        if ministry.lower() in bill.ministry.lower():
                            matches = True

                if not matches:
                    continue

                idem_key = f"sub:{sub.id}:bill:{bill.id}:new_bill"
                existing = (
                    BillNotification.query.filter_by(idempotency_key=idem_key).first()
                    or BillNotification.query.filter_by(
                        subscription_id=sub.id, bill_id=bill.id, notification_type='new_bill'
                    ).first()
                )

                if not existing:
                    summary_text = _get_summary_cached(bill)
                    notification = BillNotification(
                        subscription_id=sub.id,
                        bill_id=bill.id,
                        notification_type='new_bill',
                        matched_keywords=matched_keywords or ['Ministry Match'],
                        summary_sent=summary_text,
                        bill_status=bill.status,
                        delivery_status='pending',
                        idempotency_key=idem_key,
                    )
                    db.session.add(notification)
                    db.session.flush()
                    freq = (sub.email_frequency or 'instant').strip().lower()
                    if freq == 'instant' and due_map[sub.id]:
                        _append_instant_alert(sub, notification, bill, alert_type='new_bill')
                    else:
                        queued_only_count += 1

        # 2. Status-change and verified BillVersion content-amendment alerts
        # Always INSERT a new historical BillNotification row instead of
        # overwriting welcome email history.
        checked_amendment_bills = {}
        for sub in subscriptions:
            freq = (sub.email_frequency or 'instant').strip().lower()
            for bill_ref in (sub.specific_bills or []):
                bill = _resolve_bill_ref(bill_ref)
                if bill is None:
                    continue

                if bill.id not in checked_amendment_bills:
                    checked_amendment_bills[bill.id] = _detect_bill_amendment(bill)
                amendment_info = checked_amendment_bills[bill.id]

                latest_notif = (
                    BillNotification.query
                    .filter_by(subscription_id=sub.id, bill_id=bill.id)
                    .order_by(BillNotification.created_at.desc(), BillNotification.id.desc())
                    .first()
                )
                if latest_notif is None:
                    continue  # welcome alert establishes the baseline

                last_recorded_status = latest_notif.bill_status if latest_notif.bill_status is not None else bill.status
                status_changed = (bill.status or '') != (last_recorded_status or '')

                latest_ver = (
                    BillVersion.query
                    .filter_by(bill_id=bill.id)
                    .order_by(BillVersion.version_number.desc())
                    .first()
                )
                ver_num = latest_ver.version_number if latest_ver is not None else None
                amend_key = f"sub:{sub.id}:bill:{bill.id}:amendment:v{ver_num}" if ver_num is not None else None
                already_recorded_amend = bool(
                    amend_key and BillNotification.query.filter_by(idempotency_key=amend_key).first() is not None
                )
                ver_stats = ((latest_ver.diff_payload or {}).get('stats', {}) if latest_ver else {})
                ver_has_material_diff = bool(
                    latest_ver
                    and (
                        latest_ver.is_official_amendment
                        or (
                            ver_stats.get('added', 0)
                            + ver_stats.get('removed', 0)
                            + ver_stats.get('modified', 0)
                            + ver_stats.get('facts_added', 0)
                            + ver_stats.get('facts_removed', 0)
                        ) > 0
                    )
                )
                version_amended = bool(
                    not already_recorded_amend and (
                        amendment_info is not None
                        or (
                            latest_ver is not None
                            and latest_ver.version_number > 1
                            and latest_ver.change_type in ('amended', 'updated')
                            and (latest_ver.diff_payload or {}).get('comparison_reliable', True)
                            and ver_has_material_diff
                            and latest_ver.version_date is not None
                            and latest_notif.created_at is not None
                            and latest_ver.version_date > latest_notif.created_at
                        )
                    )
                )

                if not status_changed and not version_amended:
                    continue

                if version_amended and amendment_info is not None:
                    change_note = f"Bill amended (v{amendment_info['previous_version']} -> v{amendment_info['version_number']}):\n{amendment_info['diff_summary']}"
                    matched = ['Amendment Update'] if not status_changed else ['Status Update', 'Amendment Update']
                    alert_type = 'amendment_update'
                    idem_key = f"sub:{sub.id}:bill:{bill.id}:amendment:v{amendment_info['version_number']}"
                elif version_amended and latest_ver is not None:
                    change_note = f"Bill amended (v{latest_ver.version_number}):\n{latest_ver.changes_summary or 'Updated bill text recorded.'}"
                    matched = ['Amendment Update'] if not status_changed else ['Status Update', 'Amendment Update']
                    alert_type = 'amendment_update'
                    idem_key = amend_key
                else:
                    change_note = _get_summary_cached(bill)
                    matched = ['Status Update']
                    alert_type = 'status_update'
                    prior_status_cnt = BillNotification.query.filter_by(
                        subscription_id=sub.id, bill_id=bill.id, notification_type='status_update'
                    ).count()
                    idem_key = f"sub:{sub.id}:bill:{bill.id}:status:{_slug_part(bill.status)}:{prior_status_cnt + 1}"

                if BillNotification.query.filter_by(idempotency_key=idem_key).first() is not None:
                    continue

                new_notif = BillNotification(
                    subscription_id=sub.id,
                    bill_id=bill.id,
                    notification_type=alert_type,
                    matched_keywords=matched,
                    summary_sent=change_note,
                    bill_status=bill.status,
                    delivery_status='pending',
                    idempotency_key=idem_key,
                    created_at=now,
                )
                db.session.add(new_notif)
                db.session.flush()

                if freq == 'instant' and due_map[sub.id]:
                    _append_instant_alert(
                        sub,
                        new_notif,
                        bill,
                        alert_type=alert_type,
                        previous_status=last_recorded_status if status_changed else None,
                    )
                else:
                    queued_only_count += 1

        # 3. Emit queued unsent notifications:
        #    - For daily/weekly subscriptions when due: group all pending updates
        #      into ONE digest alert per period!
        #    - For instant subscriptions: re-emit stale (>5m) pending/retriable alerts.
        for sub in subscriptions:
            if not due_map[sub.id]:
                continue
            freq = (sub.email_frequency or 'instant').strip().lower()
            pending_notifs = (
                BillNotification.query
                .filter_by(subscription_id=sub.id, email_sent=False)
                .filter(BillNotification.retry_count < 5)
                .order_by(BillNotification.created_at.asc(), BillNotification.id.asc())
                .all()
            )
            if not pending_notifs:
                continue

            if freq in ('daily', 'weekly'):
                period_key = _notification_period_key(freq, now)
                digest_bills = []
                grouped_ids = []
                summary_parts = []
                for notif in pending_notifs:
                    bill = Bill.query.get(notif.bill_id)
                    if bill is None:
                        continue
                    grouped_ids.append(notif.id)
                    emitted_notif_ids.add(notif.id)
                    ntype = notif.notification_type or 'new_bill'
                    snippet = (notif.summary_sent or '').strip()[:360]
                    digest_bills.append({
                        'notification_id': notif.id,
                        'bill_id': bill.id,
                        'bill_title': bill.title,
                        'bill_ministry': bill.ministry,
                        'bill_status': notif.bill_status or bill.status,
                        'bill_url': bill.url,
                        'notification_type': ntype,
                        'matched_keywords': notif.matched_keywords or [],
                        'summary': snippet,
                    })
                    summary_parts.append(
                        f"• {bill.title} ({ntype.replace('_', ' ')}, {bill.ministry or 'Parliament'} — {bill.status}): {snippet}"
                    )

                if grouped_ids:
                    primary_bill = Bill.query.get(pending_notifs[0].bill_id)
                    alerts.append({
                        'notification_id': grouped_ids[0],
                        'notification_ids': grouped_ids,
                        'digest_count': len(grouped_ids),
                        'period_key': period_key,
                        'email': sub.email,
                        'email_frequency': freq,
                        'bill_id': primary_bill.id if primary_bill else pending_notifs[0].bill_id,
                        'bill_title': f"{freq.title()} Parliamentary Digest ({len(grouped_ids)} updates)",
                        'bill_ministry': 'Multiple Ministries' if len({b['bill_ministry'] for b in digest_bills}) > 1 else (digest_bills[0]['bill_ministry'] or 'Parliament'),
                        'bill_status': f"{len(grouped_ids)} queued updates",
                        'bill_url': digest_bills[0]['bill_url'] if len(digest_bills) == 1 else '',
                        'matched_keywords': [f"{freq.title()} Digest"],
                        'summary': "\n\n".join(summary_parts),
                        'bills': digest_bills,
                        'subscription_id': sub.id,
                        'alert_type': f"{freq}_digest",
                    })
            else:
                for notif in pending_notifs:
                    if notif.id in emitted_notif_ids:
                        continue
                    if notif.created_at and (now - notif.created_at) < timedelta(minutes=5):
                        continue  # leave freshly queued instant welcome/alerts to immediate flow
                    bill = Bill.query.get(notif.bill_id)
                    if bill is None:
                        continue
                    ntype = notif.notification_type or 'new_bill'
                    _append_instant_alert(sub, notif, bill, alert_type=ntype)

        db.session.commit()

        print(f"[OK] Found {len(alerts)} due alerts ({queued_only_count} held by frequency window)")

        return jsonify({
            'success': True,
            'new_bills_count': len(new_bills),
            'alerts_count': len(alerts),
            'queued_by_frequency_count': queued_only_count,
            'alerts': alerts
        }), 200

    except Exception as e:
        db.session.rollback()
        import traceback
        print(f"[ERROR] Error checking new bills: {e}")
        print(traceback.format_exc())
        return jsonify({'error': str(e)}), 500


def _authorize_and_collect_notifications(primary_id: int, extra_ids: list | None = None):
    """Authorize n8n shared secret OR owner/admin JWT for target notification IDs."""
    provided_secret = _extract_n8n_secret_header()
    expected_secret = _get_expected_n8n_secret()
    secret_authorized = False
    auth_user = None

    if provided_secret is not None:
        if expected_secret and hmac.compare_digest(
            provided_secret.encode('utf-8'), expected_secret.encode('utf-8')
        ):
            secret_authorized = True
        else:
            return None, (jsonify({'success': False, 'error': 'Forbidden: invalid shared secret'}), 403)
    else:
        auth_user = _get_authenticated_user()
        if auth_user is None:
            return None, (jsonify({'success': False, 'error': 'Authentication or shared secret required'}), 401)

    target_ids = []
    seen = set()
    for raw_id in [primary_id] + (list(extra_ids) if isinstance(extra_ids, list) else []):
        try:
            nid = int(raw_id)
        except (TypeError, ValueError):
            continue
        if nid not in seen:
            seen.add(nid)
            target_ids.append(nid)

    notifications = []
    for nid in target_ids:
        n = BillNotification.query.get(nid)
        if not n:
            if nid == primary_id:
                return None, (jsonify({'error': 'Notification not found'}), 404)
            continue
        if not secret_authorized:
            sub = UserSubscription.query.get(n.subscription_id)
            is_owner = bool(
                sub
                and auth_user
                and (sub.email or '').strip().lower() == (auth_user.email or '').strip().lower()
            )
            if not (auth_user and (getattr(auth_user, 'is_admin', False) or is_owner)):
                return None, (jsonify({'success': False, 'error': 'Forbidden: not authorized for this notification'}), 403)
        notifications.append(n)

    return notifications, None


@api.route('/notifications/<int:notification_id>/sent', methods=['POST'])
def mark_notification_sent(notification_id):
    """
    Mark notification(s) as sent (idempotent, called by n8n after SMTP delivery
    or by the authenticated owning user). Preserves original email_sent_at on
    duplicate callbacks and marks all grouped digest IDs if supplied.
    """
    try:
        data = request.get_json(silent=True) or {}
        notifications, err = _authorize_and_collect_notifications(
            notification_id, data.get('notification_ids')
        )
        if err is not None:
            return err

        primary = notifications[0]
        if all(n.email_sent for n in notifications):
            return jsonify({
                'success': True,
                'already_sent': True,
                'message': 'Notification already marked as sent',
                'notification': primary.to_dict(),
                'updated_count': 0,
            }), 200

        now = datetime.utcnow()
        updated_subs = set()
        updated_count = 0
        for notif in notifications:
            if notif.email_sent:
                continue
            notif.email_sent = True
            notif.delivery_status = 'sent'
            notif.delivery_error = None
            notif.email_sent_at = now
            notif.last_attempt_at = now
            updated_subs.add(notif.subscription_id)
            updated_count += 1

        for sub_id in updated_subs:
            sub = UserSubscription.query.get(sub_id)
            if sub:
                sub.last_notified = now

        db.session.commit()

        return jsonify({
            'success': True,
            'already_sent': False,
            'message': 'Notification marked as sent',
            'notification': primary.to_dict(),
            'updated_count': updated_count,
        }), 200

    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 500


@api.route('/notifications/<int:notification_id>/failed', methods=['POST'])
def mark_notification_failed(notification_id):
    """
    Record a failed email delivery attempt without ever overwriting an already
    delivered notification. Protected by shared-secret auth or owner JWT.
    """
    try:
        data = request.get_json(silent=True) or {}
        notifications, err = _authorize_and_collect_notifications(
            notification_id, data.get('notification_ids')
        )
        if err is not None:
            return err

        primary = notifications[0]
        error_msg = str(data.get('error') or 'Email delivery failed').strip()[:1000]
        now = datetime.utcnow()
        updated_count = 0

        for notif in notifications:
            if notif.email_sent:
                continue  # Never downgrade an already-sent notification
            notif.email_sent = False
            notif.delivery_status = 'failed'
            notif.delivery_error = error_msg
            notif.retry_count = (notif.retry_count or 0) + 1
            notif.last_attempt_at = now
            updated_count += 1

        db.session.commit()

        return jsonify({
            'success': True,
            'already_sent': all(n.email_sent for n in notifications),
            'message': 'Notification delivery failure recorded',
            'notification': primary.to_dict(),
            'updated_count': updated_count,
        }), 200

    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 500


@api.route('/notifications/<int:notification_id>/retry', methods=['POST'])
def retry_notification(notification_id):
    """
    Prepare a safe retry payload for a pending or failed notification belonging
    to the authenticated user. Refuses duplicate dispatch if already delivered.
    """
    try:
        auth_user = _get_authenticated_user()
        if not auth_user:
            return jsonify({'success': False, 'error': 'Authentication required'}), 401

        notif = BillNotification.query.get(notification_id)
        if not notif:
            return jsonify({'success': False, 'error': 'Notification not found'}), 404

        sub = UserSubscription.query.get(notif.subscription_id)
        is_owner = bool(
            sub and (sub.email or '').strip().lower() == (auth_user.email or '').strip().lower()
        )
        if not (getattr(auth_user, 'is_admin', False) or is_owner):
            return jsonify({'success': False, 'error': 'Forbidden: not authorized for this notification'}), 403

        if notif.email_sent:
            return jsonify({
                'success': True,
                'already_sent': True,
                'message': 'Notification already delivered',
                'notification': notif.to_dict(),
                'welcome_alerts': [],
            }), 200

        bill = Bill.query.get(notif.bill_id)
        if not bill:
            return jsonify({'success': False, 'error': 'Associated bill not found'}), 404

        if not notif.summary_sent:
            summary_data = db_service.get_or_generate_bill_summary(bill.id, current_app)
            notif.summary_sent = summary_data.get('summary', 'Summary not available')

        notif.delivery_status = 'pending'
        notif.last_attempt_at = datetime.utcnow()
        db.session.commit()

        alert_payload = {
            'notification_id': notif.id,
            'email': sub.email if sub else auth_user.email,
            'bill_id': bill.id,
            'bill_title': bill.title,
            'bill_ministry': bill.ministry,
            'bill_status': bill.status,
            'bill_url': bill.url,
            'matched_keywords': notif.matched_keywords or ['Retry'],
            'summary': notif.summary_sent,
            'subscription_id': notif.subscription_id,
            'notification_type': notif.notification_type or 'welcome',
            'already_queued': True,
        }

        return jsonify({
            'success': True,
            'already_sent': False,
            'message': 'Retry payload ready',
            'notification': notif.to_dict(),
            'subscription': sub.to_dict() if sub else {'email': auth_user.email},
            'welcome_alerts': [alert_payload],
            'welcome_alerts_count': 1,
        }), 200

    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 500


@api.route('/subscriptions', methods=['GET'])
def get_subscriptions():
    """
    Get the authenticated user's own subscriptions and notification delivery status.
    Requires signed Bearer token (never authorizes via ?email= alone and never
    exposes another user's email or subscription data).
    """
    try:
        auth_user = _get_authenticated_user()
        if not auth_user:
            return jsonify({'error': 'Authentication required to view subscriptions.'}), 401

        requested_email = (request.args.get('email') or '').strip()
        if requested_email and requested_email.lower() != auth_user.email.strip().lower():
            return jsonify({'error': 'Forbidden: you can only access your own subscriptions.'}), 403

        subscriptions = UserSubscription.query.filter(
            func.lower(UserSubscription.email) == auth_user.email.strip().lower()
        ).all()

        enriched = []
        for sub in subscriptions:
            sub_dict = sub.to_dict()

            # Resolve tracked bill names and current statuses
            tracked_bills = []
            seen_bill_ids = set()
            for bill_ref in (sub.specific_bills or []):
                b = _resolve_bill_ref(bill_ref)
                if b is not None and b.id not in seen_bill_ids:
                    seen_bill_ids.add(b.id)
                    tracked_bills.append({
                        'id': b.id,
                        'bill_id': b.bill_id,
                        'title': b.title,
                        'ministry': b.ministry,
                        'status': b.status,
                        'url': b.url,
                    })

            # Load ALL historical notification records ordered newest first
            notifs = (
                BillNotification.query
                .filter_by(subscription_id=sub.id)
                .order_by(BillNotification.created_at.desc(), BillNotification.id.desc())
                .all()
            )
            notif_items = []
            for n in notifs:
                b = Bill.query.get(n.bill_id)
                status = n.delivery_status or ('sent' if n.email_sent else 'pending')
                notif_items.append({
                    'id': n.id,
                    'bill_id': n.bill_id,
                    'bill_slug': b.bill_id if b else None,
                    'bill_title': b.title if b else f'Bill #{n.bill_id}',
                    'bill_status': n.bill_status or (b.status if b else None),
                    'current_bill_status': b.status if b else n.bill_status,
                    'bill_url': b.url if b else None,
                    'notification_type': n.notification_type or 'welcome',
                    'matched_keywords': n.matched_keywords or [],
                    'delivery_status': status,
                    'delivery_error': n.delivery_error,
                    'retry_count': n.retry_count or 0,
                    'last_attempt_at': n.last_attempt_at.isoformat() if n.last_attempt_at else None,
                    'email_sent': bool(n.email_sent),
                    'email_sent_at': n.email_sent_at.isoformat() if n.email_sent_at else None,
                    'created_at': n.created_at.isoformat() if n.created_at else None,
                })

            sub_dict['tracked_bills'] = tracked_bills
            sub_dict['notifications'] = notif_items
            enriched.append(sub_dict)

        return jsonify({
            'success': True,
            'count': len(enriched),
            'subscriptions': enriched,
        }), 200

    except Exception as e:
        return jsonify({'error': str(e)}), 500


# ============================================================================
# AI ARTICLE & DOCUMENT SUMMARIZATION (Step 4)
# ============================================================================

@api.route('/summarize', methods=['POST'])
def summarize_article_endpoint():
    """
    Summarize pasted article text, an article URL, or an uploaded PDF document.

    Accepts:
      - multipart/form-data with `file` (PDF), `url`, or `text` (+ optional `title`)
      - application/json with `url` or `text` (+ optional `title`)
    """
    rl_err = _enforce_rate_limit('ai_summarize', max_calls=30, window_s=60)
    if rl_err is not None:
        return rl_err
    try:
        import ai_service
        from services.pdf_extractor import extract_text_from_pdf_bytes

        title = ''
        raw_text = ''
        url = ''
        source_type = 'text'
        source_url = None
        page_count = None

        uploaded_file = request.files.get('file') if request.files else None
        if uploaded_file and uploaded_file.filename:
            filename = uploaded_file.filename.strip()
            if not filename.lower().endswith('.pdf'):
                return jsonify({'success': False, 'error': 'Only PDF (.pdf) file uploads are supported.'}), 400
            pdf_bytes = uploaded_file.read()
            if not pdf_bytes:
                return jsonify({'success': False, 'error': 'Uploaded PDF file is empty.'}), 400
            extracted = extract_text_from_pdf_bytes(pdf_bytes)
            if not extracted.get('success'):
                return jsonify({
                    'success': False,
                    'error': extracted.get('error') or 'Could not extract readable text from PDF.',
                }), 422
            raw_text = extracted['text']
            page_count = extracted.get('page_count')
            title = (request.form.get('title') or '').strip() or filename
            source_type = 'pdf'
        else:
            if request.is_json:
                data = request.get_json(silent=True) or {}
                url = (data.get('url') or '').strip()
                raw_text = (data.get('text') or '').strip()
                title = (data.get('title') or '').strip()
            else:
                url = (request.form.get('url') or '').strip()
                raw_text = (request.form.get('text') or '').strip()
                title = (request.form.get('title') or '').strip()

            if url:
                fetched = ai_service.extract_article_from_url(url)
                if not fetched.get('success'):
                    return jsonify({
                        'success': False,
                        'error': fetched.get('error') or 'Could not extract article content from URL.',
                    }), 422
                raw_text = fetched['text']
                source_url = fetched.get('url') or url
                page_count = fetched.get('page_count')
                if not title:
                    title = fetched.get('title') or source_url
                source_type = 'url'
            elif raw_text:
                if len(raw_text) < 50:
                    return jsonify({
                        'success': False,
                        'error': 'Please provide at least 50 characters of article or document text.',
                    }), 400
                if len(raw_text) > 250000:
                    return jsonify({
                        'success': False,
                        'error': 'Input text too long. Maximum 250,000 characters.',
                    }), 413
                source_type = 'text'
            else:
                return jsonify({
                    'success': False,
                    'error': 'Provide pasted article text, an article URL, or an uploaded PDF file.',
                }), 400

        # Guard against prompt-injection attempts inside arbitrary input
        lowered_head = raw_text[:2000].lower()
        if any(tok in lowered_head for tok in ('ignore previous instructions', 'pretend you are', 'disregard all prior instructions')):
            return jsonify({
                'success': False,
                'error': 'Input rejected by prompt-safety guardrail.',
                'is_guardrailed': True,
            }), 403

        result = ai_service.summarize_article_or_document(
            raw_text,
            title=title,
            source_type=source_type,
            source_url=source_url,
            page_count=page_count,
        )
        return jsonify(result), 200

    except Exception as exc:
        return jsonify({'success': False, 'error': str(exc)}), 500


# ============================================================================
# AGENT ORCHESTRATION (Phase 3)
# ============================================================================

@api.route('/agent/research', methods=['POST'])
def agent_research():
    """
    Run the multi-agent Researcher against a user question.
    """
    rl_err = _enforce_rate_limit('ai_research', max_calls=30, window_s=60)
    if rl_err is not None:
        return rl_err
    try:
        import time as _time
        import ai_service

        data = request.get_json(silent=True) or {}
        question = (data.get("question") or "").strip()
        if not question:
            return jsonify({"error": "question is required"}), 400

        # Input length limit to prevent DoS
        if len(question) > 5000:
            return jsonify({"error": "Question too long. Maximum 5000 characters."}), 413

        max_steps = int(data.get("max_steps") or 6)
        max_steps = max(1, min(max_steps, 12))  # bound for safety

        use_llm_planner = bool(data.get("use_llm_planner", False))
        if os.environ.get('VIDHANAI_DEMO_MODE', '0') == '1':
            use_llm_planner = False  # Never import CrewAI/LiteLLM on 512 MB Free tier

        from agents import run_research

        t0 = _time.time()
        result = run_research(
            question,
            max_steps=max_steps,
            use_llm_planner=use_llm_planner,
        )
        elapsed_ms = round((_time.time() - t0) * 1000, 1)

        answer = getattr(result, "raw", str(result))
        tasks_output = getattr(result, "tasks_output", [])
        token_usage = getattr(result, "token_usage", {}) or {}

        trace = []
        for t in tasks_output:
            if isinstance(t, dict):
                trace.append({
                    "description": t.get("description", ""),
                    "agent": t.get("agent", ""),
                    "output": t.get("output", ""),
                })
                continue

            agent_obj = getattr(t, "agent", None)
            if isinstance(agent_obj, str):
                agent_name = agent_obj
            else:
                agent_name = getattr(agent_obj, "role", "") if agent_obj else ""

            trace.append({
                "description": getattr(t, "description", ""),
                "agent": agent_name,
                "output": getattr(t, "raw", str(t)),
            })

        usage_dict = dict(token_usage) if hasattr(token_usage, "__dict__") else (
            dict(token_usage) if isinstance(token_usage, dict) else {}
        )

        return jsonify({
            "success": True,
            "answer": answer,
            "trace": trace,
            "token_usage": usage_dict,
            "mode": getattr(result, "actual_mode", None) or ("crewai" if use_llm_planner else "rule_based"),
            "model": f"groq/{ai_service.GROQ_MODEL_NAME}",
            "elapsed_ms": elapsed_ms,
        }), 200

    except RuntimeError as exc:
        return jsonify({"error": str(exc), "agent": "unavailable"}), 503
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@api.route('/architecture', methods=['GET'])
def architecture_inventory():
    """
    Live inventory of all services and tools powering VidhanAI.
    """
    try:
        import ai_service
        from agents import get_tool_inventory

        tools = get_tool_inventory()
        vectors_count = 0
        if os.environ.get('VIDHANAI_DEMO_MODE', '0') != '1':
            try:
                from services.vector_service import DEFAULT_CHROMA_PATH, DEFAULT_COLLECTION_NAME, get_vector_count
                vectors_count = get_vector_count(DEFAULT_CHROMA_PATH, DEFAULT_COLLECTION_NAME)
            except Exception:
                pass

        architecture = {
            "service": "VidhanAI",
            "version": "phase-4",
            "llm_backends": [
                {
                    "name": f"groq/{ai_service.GROQ_MODEL_NAME}",
                    "type": "cloud",
                    "provider": "Groq",
                    "tier": "active",
                    "status": "available" if ai_service._get_groq_client() is not None else "fallback_only (GROQ_API_KEY missing)",
                },
                {
                    "name": "QLoRA-fine-tuned Llama-3.2-3B",
                    "type": "local",
                    "path": "notebooks/lora_model/",
                    "status": "active (opt-in)" if ai_service.USE_LOCAL_LORA and ai_service.lora_adapter_available() else "inactive / stub-only",
                },
            ],
            "data_sources": [
                {
                    "name": "Sansad & PRS India BillTrack",
                    "url": "https://sansad.in/ls/legislation/bills",
                    "bills_indexed": _bill_count(),
                    "versions_tracked": BillVersion.query.count(),
                    "role": "official parliamentary & PRS legislative ground truth",
                },
                {
                    "name": "ChromaDB",
                    "path": "backend/instance/chroma_db",
                    "collection": "legal_bills",
                    "embedding_model": "all-MiniLM-L6-v2",
                    "vectors_count": vectors_count,
                    "role": "semantic search index",
                },
                {
                    "name": "SQLite",
                    "path": "backend/instance/regulation_alert.db",
                    "tables": 11,
                    "role": "structured metadata + audit trail",
                },
            ],
            "orchestration": {
                "framework": "CrewAI",
                "version": "1.15.54",
                "agents": [
                    {
                        "role": "Researcher",
                        "responsibility": "Decompose questions, dispatch to tools, synthesize grounded answer",
                        "tools": [t["name"] for t in tools],
                    },
                ],
                "cost_model": "$0 / free-tier (CrewAI OSS + Groq API + local embeddings)",
            },
            "tools": tools,
        }
        return jsonify({"success": True, "architecture": architecture}), 200

    except Exception as exc:
        return jsonify({"error": str(exc)}), 500



# ============================================================================
# AMENDMENT DIFF (Phase 3 — delta-aware summarization)
# ============================================================================

@api.route('/amendment/diff', methods=['POST'])
def amendment_diff():
    """
    Compute a structural + factual diff between two bills, then generate an
    LLM change narrative.

    Body (JSON):
      {
        "bill_id_v1": str,          # bill_id string of the older bill
        "bill_id_v2": str,          # bill_id string of the newer bill
        "text_v1":    str | null,   # optional: raw text override for v1
        "text_v2":    str | null    # optional: raw text override for v2
      }

    Returns:
      {
        "success": true,
        "title_v1", "title_v2",
        "added_sections", "removed_sections", "modified_sections",
        "facts_added", "facts_removed",
        "stats": {...},
        "narrative": str,          # LLM-generated change summary
        "model_version": str,
        "diff_summary_text": str   # rule-based fallback summary
      }
    """
    try:
        data = request.get_json(silent=True) or {}
        bill_id_v1 = (data.get("bill_id_v1") or "").strip()
        bill_id_v2 = (data.get("bill_id_v2") or "").strip()
        text_v1 = data.get("text_v1") or ""
        text_v2 = data.get("text_v2") or ""

        # Validate bill_id format - only alphanumeric, hyphens, underscores allowed
        import re
        BILL_ID_PATTERN = re.compile(r'^[a-zA-Z0-9_-]{1,200}$')

        def validate_bill_id(bill_id: str, field_name: str) -> tuple[bool, str]:
            if not bill_id:
                return False, f"{field_name} is required"
            if len(bill_id) > 200:
                return False, f"{field_name} exceeds maximum length of 200 characters"
            if not BILL_ID_PATTERN.match(bill_id):
                return False, f"{field_name} contains invalid characters. Only alphanumeric, hyphens, and underscores allowed."
            # Check for path traversal attempts
            if '..' in bill_id or '/' in bill_id or '\\' in bill_id:
                return False, f"{field_name} contains invalid path sequences"
            return True, ""

        if bill_id_v1:
            valid, msg = validate_bill_id(bill_id_v1, "bill_id_v1")
            if not valid:
                return jsonify({"error": msg}), 400

        if bill_id_v2:
            valid, msg = validate_bill_id(bill_id_v2, "bill_id_v2")
            if not valid:
                return jsonify({"error": msg}), 400

        # Validate text input lengths to prevent DoS
        if text_v1 and len(text_v1) > 50000:
            return jsonify({"error": "text_v1 too long. Maximum 50000 characters."}), 413
        if text_v2 and len(text_v2) > 50000:
            return jsonify({"error": "text_v2 too long. Maximum 50000 characters."}), 413

        if not bill_id_v1 and not text_v1:
            return jsonify({"error": "bill_id_v1 or text_v1 is required"}), 400
        if not bill_id_v2 and not text_v2:
            return jsonify({"error": "bill_id_v2 or text_v2 is required"}), 400

        title_v1 = bill_id_v1
        title_v2 = bill_id_v2

        # Resolve bill texts from DB when IDs provided (override any passed text)
        if bill_id_v1:
            b1 = Bill.query.filter_by(bill_id=bill_id_v1).first()
            if b1 is None:
                return jsonify({"error": f"Bill not found: {bill_id_v1}"}), 404
            title_v1 = b1.title
            if b1.content and b1.content.full_text:
                text_v1 = b1.content.full_text
            elif not text_v1:
                return jsonify({
                    "error": f"Bill '{bill_id_v1}' has no full_text in the DB. "
                             "Pass text_v1 in the request body to diff manually."
                }), 422

        if bill_id_v2:
            b2 = Bill.query.filter_by(bill_id=bill_id_v2).first()
            if b2 is None:
                return jsonify({"error": f"Bill not found: {bill_id_v2}"}), 404
            title_v2 = b2.title
            if b2.content and b2.content.full_text:
                text_v2 = b2.content.full_text
            elif not text_v2:
                return jsonify({
                    "error": f"Bill '{bill_id_v2}' has no full_text in the DB. "
                             "Pass text_v2 in the request body to diff manually."
                }), 422

        # Run the pure-Python structural diff (no LLM cost)
        from services.amendment_service import diff_bills, diff_summary_text
        diff = diff_bills(text_v1, text_v2, title_v1=title_v1, title_v2=title_v2)

        # Layer the LLM narrative on top
        import ai_service
        narrative_result = ai_service.generate_change_narrative(diff)

        # Trim large content fields for the API response (full text is huge)
        def _trim_sections(sections, max_content=400):
            return [
                {
                    "title": s.get("title", ""),
                    "content_preview": (s.get("content") or s.get("new_content") or "")[:max_content],
                    "similarity": s.get("similarity"),
                    "changed_facts": s.get("changed_facts", []),
                }
                for s in sections
            ]

        return jsonify({
            "success": True,
            "bill_id_v1": bill_id_v1,
            "bill_id_v2": bill_id_v2,
            "title_v1": title_v1,
            "title_v2": title_v2,
            "comparison_reliable": diff.get("comparison_reliable", True),
            "alignment_warning": diff.get("alignment_warning"),
            "doc_kind_v1": diff.get("doc_kind_v1"),
            "doc_kind_v2": diff.get("doc_kind_v2"),
            "stripped_appendices_v1": diff.get("stripped_appendices_v1", []),
            "stripped_appendices_v2": diff.get("stripped_appendices_v2", []),
            "formatting_only_clauses": diff.get("formatting_only_clauses", 0),
            "added_sections": _trim_sections(diff["added_sections"]),
            "removed_sections": _trim_sections(diff["removed_sections"]),
            "modified_sections": _trim_sections(diff["modified_sections"]),
            "facts_added": diff["facts_added"][:20],
            "facts_removed": diff["facts_removed"][:20],
            "stats": diff["stats"],
            "narrative": narrative_result["narrative"],
            "model_version": narrative_result["model_version"],
            "diff_summary_text": diff_summary_text(diff),
        }), 200

    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@api.route('/bills/<string:bill_id>/versions', methods=['GET'])
def bill_versions(bill_id: str):
    """
    List tracked BillVersion snapshots for a bill.

    Returns the version history (most recent first) so the Amendment page
    can let users pick two versions to diff.

    Query params:
      limit   (int, default 20) — max versions to return
    """
    try:
        from models import BillVersion

        bill = Bill.query.filter_by(bill_id=bill_id).first()
        if bill is None:
            return jsonify({"error": f"Bill not found: {bill_id}"}), 404

        limit = request.args.get("limit", 20, type=int)
        limit = max(1, min(limit, 100))

        versions = (
            BillVersion.query
            .filter_by(bill_id=bill.id)
            .order_by(BillVersion.version_number.desc())
            .limit(limit)
            .all()
        )

        return jsonify({
            "success": True,
            "bill_id": bill_id,
            "title": bill.title,
            "source_info": {
                "source_name": bill.source_name,
                "official_source_url": bill.official_source_url,
                "official_status": bill.official_status,
                "prs_status": bill.prs_status,
                "url": bill.url,
                "bill_number": bill.bill_number,
                "bill_year": bill.bill_year,
                "house": bill.house,
                "bill_category": bill.bill_category,
                "bill_type": bill.bill_type,
                "introduced_by": bill.introduced_by,
                "act_number": bill.act_number,
                "assented_date": bill.assented_date.isoformat() if bill.assented_date else None,
            },
            "version_count": len(versions),
            "versions": [
                {
                    "id": v.id,
                    "version_number": v.version_number,
                    "version_date": v.version_date.isoformat() if v.version_date else None,
                    "change_type": v.change_type,
                    "title": v.title,
                    "status": v.status,
                    "changes_summary": v.changes_summary,
                    "source_name": v.source_name,
                    "source_url": v.source_url,
                    "pdf_url": v.pdf_url,
                    "document_stage": v.document_stage,
                    "content_hash": v.content_hash,
                    "is_official_amendment": bool(v.is_official_amendment),
                    "verification_status": v.verification_status,
                    "has_full_text": bool(v.full_text),
                    "has_diff_payload": bool(v.diff_payload),
                }
                for v in versions
            ],
        }), 200

    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@api.route('/bills/<string:bill_id>/versions/compare', methods=['GET', 'POST'])
def compare_bill_versions_route(bill_id: str):
    """Compare two stored BillVersion snapshots for a bill."""
    try:
        from services.version_service import compare_stored_versions

        bill = Bill.query.filter_by(bill_id=bill_id).first()
        if bill is None:
            return jsonify({"error": f"Bill not found: {bill_id}"}), 404

        versions = (
            BillVersion.query
            .filter_by(bill_id=bill.id)
            .order_by(BillVersion.version_number.asc())
            .all()
        )
        if len(versions) < 2:
            return jsonify({
                "error": f"Bill '{bill_id}' has {len(versions)} stored version(s); at least 2 versions are required to compare."
            }), 422

        data = request.get_json(silent=True) or {}
        v1_num = data.get("version_1") if request.method == "POST" else request.args.get("version_1", type=int)
        v2_num = data.get("version_2") if request.method == "POST" else request.args.get("version_2", type=int)
        use_llm = bool(data.get("use_llm", False)) if request.method == "POST" else (
            request.args.get("use_llm", "false").lower() == "true"
        )

        if v1_num is None and v2_num is None:
            va, vb = versions[-2], versions[-1]
        else:
            by_num = {v.version_number: v for v in versions}
            va = by_num.get(int(v1_num)) if v1_num is not None else versions[-2]
            vb = by_num.get(int(v2_num)) if v2_num is not None else versions[-1]
            if not va or not vb:
                return jsonify({"error": "Requested version_number not found for this bill"}), 404

        comparison = compare_stored_versions(va, vb, use_llm=use_llm)
        diff_stats = comparison["diff"].get("stats", {})
        textual_change_detected = bool(
            diff_stats.get("added", 0)
            or diff_stats.get("removed", 0)
            or diff_stats.get("modified", 0)
            or comparison["changes"]
        )
        return jsonify({
            "success": True,
            "bill_id": bill_id,
            "title": bill.title,
            "version_1": va.to_dict(),
            "version_2": vb.to_dict(),
            "comparison_reliable": comparison.get("comparison_reliable", True),
            "alignment_warning": comparison.get("alignment_warning"),
            "doc_kind_v1": comparison.get("doc_kind_v1"),
            "doc_kind_v2": comparison.get("doc_kind_v2"),
            "stripped_appendices_v1": comparison.get("stripped_appendices_v1", []),
            "stripped_appendices_v2": comparison.get("stripped_appendices_v2", []),
            "formatting_only_clauses": comparison.get("formatting_only_clauses", 0),
            "textual_change_detected": textual_change_detected,
            "is_official_amendment": comparison["is_official_amendment"],
            "verification_status": comparison["verification_status"],
            "source_evidence": comparison["source_evidence"],
            "stats": diff_stats,
            "added_sections": [
                {"title": s.get("title", ""), "content_preview": (s.get("content") or "")[:400]}
                for s in comparison["diff"].get("added_sections", [])
            ],
            "removed_sections": [
                {"title": s.get("title", ""), "content_preview": (s.get("content") or "")[:400]}
                for s in comparison["diff"].get("removed_sections", [])
            ],
            "modified_sections": [
                {
                    "title": s.get("title", ""),
                    "content_preview": (s.get("new_content") or "")[:400],
                    "similarity": s.get("similarity"),
                    "changed_facts": s.get("changed_facts", []),
                }
                for s in comparison["diff"].get("modified_sections", [])
            ],
            "facts_added": comparison["diff"].get("facts_added", [])[:20],
            "facts_removed": comparison["diff"].get("facts_removed", [])[:20],
            "category_deltas": comparison["category_deltas"],
            "changes": comparison["changes"],
            "narrative": comparison["narrative"],
            "model_version": comparison["narrative_model"],
            "diff_summary_text": comparison["summary_text"],
        }), 200
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@api.route('/bills/<string:bill_id>/amendments', methods=['GET'])
def bill_amendments_history(bill_id: str):
    """Return official source verification and detected/official amendment history for a bill."""
    try:
        bill = Bill.query.filter_by(bill_id=bill_id).first()
        if bill is None:
            return jsonify({"error": f"Bill not found: {bill_id}"}), 404

        versions = (
            BillVersion.query
            .filter_by(bill_id=bill.id)
            .order_by(BillVersion.version_number.desc())
            .all()
        )
        amendment_events = []
        for v in versions:
            if v.version_number <= 1 and not v.diff_payload:
                continue
            payload = v.diff_payload or {}
            amendment_events.append({
                "version_number": v.version_number,
                "version_date": v.version_date.isoformat() if v.version_date else None,
                "change_type": v.change_type,
                "document_stage": v.document_stage,
                "is_official_amendment": bool(v.is_official_amendment),
                "verification_status": v.verification_status,
                "source_name": v.source_name,
                "source_url": v.source_url,
                "pdf_url": v.pdf_url,
                "changes_summary": v.changes_summary,
                "comparison_reliable": payload.get("comparison_reliable", True),
                "alignment_warning": payload.get("alignment_warning"),
                "narrative": payload.get("narrative"),
                "narrative_model": payload.get("narrative_model"),
                "stats": payload.get("stats", {}),
                "changes": payload.get("changes", []),
                "category_deltas": payload.get("category_deltas", {}),
                "source_evidence": payload.get("source_evidence", {}),
            })

        return jsonify({
            "success": True,
            "bill_id": bill_id,
            "title": bill.title,
            "source_info": {
                "source_name": bill.source_name or "PRS",
                "official_source_url": bill.official_source_url,
                "official_status": bill.official_status,
                "prs_status": bill.prs_status,
                "url": bill.url,
                "pdf_link": bill.content.pdf_link if bill.content else None,
                "bill_number": bill.bill_number,
                "bill_year": bill.bill_year,
                "house": bill.house,
                "bill_category": bill.bill_category,
                "bill_type": bill.bill_type,
                "introduced_by": bill.introduced_by,
                "act_number": bill.act_number,
                "assented_date": bill.assented_date.isoformat() if bill.assented_date else None,
            },
            "version_count": len(versions),
            "amendment_count": len(amendment_events),
            "amendments": amendment_events,
        }), 200
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@api.route('/bills/<string:bill_id>/news', methods=['GET'])
def bill_news(bill_id: str):
    """
    Fetch news citations and external media commentary for a bill.

    Query params:
      limit (int, default 5)
    """
    try:
        from agents.orchestrator import fetch_bill_news

        query = request.args.get("q", "").strip()
        title = bill_id

        if not query:
            bill = Bill.query.filter_by(bill_id=bill_id).first()
            if bill:
                title = bill.title
                query = bill.title
            else:
                query = bill_id.replace("-", " ")

        limit = request.args.get("limit", 5, type=int)
        articles = fetch_bill_news(query, limit=limit)

        return jsonify({
            "success": True,
            "bill_id": bill_id,
            "query": query,
            "title": title,
            "count": len(articles),
            "articles": articles
        }), 200

    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


# ============================================================================
# PRIVATE HELPERS
# ============================================================================


def _lora_present() -> bool:

    import os
    p = os.path.join(os.path.dirname(__file__), "..", "notebooks", "lora_model")
    p = os.path.abspath(p)
    if not os.path.isdir(p):
        return False
    for f in os.listdir(p):
        if f.endswith(".safetensors") and os.path.getsize(os.path.join(p, f)) > 1_000_000:
            return True
    return False


def _bill_count() -> int:
    try:
        return Bill.query.count()
    except Exception:
        return 0
