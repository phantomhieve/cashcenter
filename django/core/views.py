import json
import logging
import re
from urllib.parse import urlparse, urlunparse
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.hashers import check_password, make_password
from django.core.cache import cache
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods
from .forms import FinancialPasswordChangeForm
from .models import FinancialYear

logger = logging.getLogger(__name__)
rum_logger = logging.getLogger('cashcenter.rum')

FY_RATE_LIMIT_MAX_ATTEMPTS = 5
FY_RATE_LIMIT_WINDOW_SECONDS = 300
RUM_RATE_LIMIT_MAX = 60
RUM_RATE_LIMIT_WINDOW = 60
RUM_MAX_BODY_BYTES = 2048
_ALLOWED_NAV_TYPES = frozenset({'navigate', 'reload', 'back_forward', 'prerender'})
_ALLOWED_PROTOS = frozenset({'h2', 'h3', 'http/1.1', 'http/1.0', 'unknown'})
_SAFE_STR_RE = re.compile(r'[\r\n\t\x00-\x1f\x7f"\\]+')


def _client_ip(request):
    cf_ip = request.META.get('HTTP_CF_CONNECTING_IP', '').strip()
    if cf_ip:
        return _SAFE_STR_RE.sub('', cf_ip).replace(' ', '')[:64] or 'unknown'
    real_ip = request.META.get('HTTP_X_REAL_IP', '').strip()
    if real_ip:
        return _SAFE_STR_RE.sub('', real_ip).replace(' ', '')[:64] or 'unknown'
    xff = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if xff:
        first = xff.split(',')[0].strip()
        if first:
            return _SAFE_STR_RE.sub('', first).replace(' ', '')[:64] or 'unknown'
    return _SAFE_STR_RE.sub('', request.META.get('REMOTE_ADDR', 'unknown')).replace(' ', '')[:64] or 'unknown'


def _rate_limit_key(request, scope='fy_pw'):
    user_id = getattr(request.user, 'pk', None) or 'anon'
    return f"pw_rl:{scope}:{user_id}:{_client_ip(request)}"


def is_password_rate_limited(request, scope='fy_pw'):
    """Return True if the user/IP has exceeded failed password attempts."""
    return cache.get(_rate_limit_key(request, scope), 0) >= FY_RATE_LIMIT_MAX_ATTEMPTS


def record_password_failure(request, scope='fy_pw'):
    """Increment failed password attempt counter with a 5-minute window."""
    key = _rate_limit_key(request, scope)
    attempts = cache.get(key, 0) + 1
    cache.set(key, attempts, timeout=FY_RATE_LIMIT_WINDOW_SECONDS)
    return attempts


def clear_password_failures(request, scope='fy_pw'):
    """Clear failed password attempt counter on successful verification."""
    cache.delete(_rate_limit_key(request, scope))


def _verify_fy_password(user, password):
    """Check the FY password against the user's hashed profile password."""
    if not password:
        return False
    if not hasattr(user, 'profile'):
        from .models import UserProfile
        UserProfile.objects.create(user=user)

    stored = user.profile.financial_year_password
    if not stored:
        return False
    return check_password(password, stored)


@login_required
@require_http_methods(["POST"])
def verify_financial_password(request):
    if is_password_rate_limited(request, scope='fy_pw'):
        return JsonResponse(
            {'success': False, 'message': 'Too many failed attempts. Please try again in 5 minutes.'},
            status=429,
        )
    try:
        data = json.loads(request.body)
        password = data.get('password')

        if _verify_fy_password(request.user, password):
            clear_password_failures(request, scope='fy_pw')
            return JsonResponse({'success': True})
        record_password_failure(request, scope='fy_pw')
        return JsonResponse({'success': False, 'message': 'Incorrect Password'})
    except Exception as e:
        logger.warning("Error verifying financial password: %s", e)
        return JsonResponse({'success': False, 'message': 'Invalid request data'}, status=400)


@login_required
@require_http_methods(["POST"])
def switch_financial_year(request):
    """Switch the active financial year for this session (password-protected)."""
    fy_id = request.POST.get('year')
    password = request.POST.get('password')

    if is_password_rate_limited(request, scope='fy_pw'):
        messages.error(request, "Too many failed attempts. Please try again in 5 minutes.")
    elif not _verify_fy_password(request.user, password):
        record_password_failure(request, scope='fy_pw')
        messages.error(request, "Incorrect Financial Year Password")
    elif fy_id:
        clear_password_failures(request, scope='fy_pw')
        try:
            fy = FinancialYear.objects.get(id=fy_id)
            request.session['financial_year_id'] = fy.id
            request.financial_year = fy
            messages.success(request, f"Financial Year changed to {fy}")
        except FinancialYear.DoesNotExist:
            messages.error(request, "Invalid Financial Year selected")

    referer = request.META.get('HTTP_REFERER', '/')
    parsed = urlparse(referer)
    clean_url = urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, '', ''))
    if not url_has_allowed_host_and_scheme(clean_url, allowed_hosts={request.get_host()}):
        clean_url = '/'
    return redirect(clean_url)


@login_required
def change_financial_password(request):
    if request.method == 'POST':
        form = FinancialPasswordChangeForm(request.user, request.POST)
        if form.is_valid():
            new_password = form.cleaned_data['new_password']
            profile = request.user.profile
            profile.financial_year_password = make_password(new_password)
            profile.save()
            messages.success(request, "Financial Year password updated successfully.")
            return redirect('ledger_base_list')
    else:
        form = FinancialPasswordChangeForm(request.user)

    return render(request, 'core/change_financial_password.html', {'form': form})


def _clamp_ms(raw, max_val=600000):
    try:
        val = int(round(float(raw)))
    except (TypeError, ValueError):
        return -1
    if val < 0 or val > max_val:
        return -1
    return val


@login_required
@require_http_methods(["POST"])
def perf_beacon(request):
    """Record anonymized browser Navigation Timing metrics to diagnose client/ISP/render stalls."""
    rl_key = f"rum_rl:{request.user.pk}:{_client_ip(request)}"
    hits = cache.get(rl_key, 0) + 1
    if hits > RUM_RATE_LIMIT_MAX:
        return HttpResponse(status=429)
    cache.set(rl_key, hits, timeout=RUM_RATE_LIMIT_WINDOW)

    if len(request.body) > RUM_MAX_BODY_BYTES:
        return HttpResponse(status=400)

    try:
        data = json.loads(request.body.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return HttpResponse(status=400)

    if not isinstance(data, dict):
        return HttpResponse(status=400)

    raw_path = str(data.get('path', '/'))
    path = _SAFE_STR_RE.sub('', raw_path)[:120]
    if not path.startswith('/'):
        path = '/'

    nav_type = str(data.get('nav_type', 'navigate')).lower()
    if nav_type not in _ALLOWED_NAV_TYPES:
        nav_type = 'navigate'

    proto = str(data.get('proto', 'unknown')).lower()
    if proto not in _ALLOWED_PROTOS:
        proto = 'unknown'

    dns_ms = _clamp_ms(data.get('dns_ms'))
    tcp_ms = _clamp_ms(data.get('tcp_ms'))
    tls_ms = _clamp_ms(data.get('tls_ms'))
    ttfb_ms = _clamp_ms(data.get('ttfb_ms'))
    dl_ms = _clamp_ms(data.get('download_ms'))
    dom_ms = _clamp_ms(data.get('dom_ms'))
    load_ms = _clamp_ms(data.get('load_ms'))
    fcp_ms = _clamp_ms(data.get('fcp_ms'))
    transfer_kb = _clamp_ms(data.get('transfer_kb'), max_val=100000)
    res_count = _clamp_ms(data.get('res_count'), max_val=500)
    slow_res = _clamp_ms(data.get('slow_res'), max_val=500)
    slow_res_max_ms = _clamp_ms(data.get('slow_res_max_ms'))

    cf_ray = _SAFE_STR_RE.sub('', request.META.get('HTTP_CF_RAY', '-')).replace(' ', '')[:48] or '-'
    ua = _SAFE_STR_RE.sub(' ', request.META.get('HTTP_USER_AGENT', '-')).strip()[:120] or '-'
    username = _SAFE_STR_RE.sub('', request.user.get_username()).replace(' ', '_')[:48] or '-'

    is_slow = (load_ms >= 2000) or (ttfb_ms >= 800) or (slow_res_max_ms >= 1000)
    log_fn = rum_logger.warning if is_slow else rum_logger.info
    log_fn(
        'event=rum user=%s ip=%s cf_ray=%s path="%s" nav=%s proto=%s '
        'dns_ms=%d tcp_ms=%d tls_ms=%d ttfb_ms=%d dl_ms=%d dom_ms=%d load_ms=%d fcp_ms=%d '
        'kb=%d res=%d slow_res=%d slow_res_max_ms=%d slow=%d ua="%s"',
        username,
        _client_ip(request),
        cf_ray,
        path,
        nav_type,
        proto,
        dns_ms,
        tcp_ms,
        tls_ms,
        ttfb_ms,
        dl_ms,
        dom_ms,
        load_ms,
        fcp_ms,
        transfer_kb,
        res_count,
        slow_res,
        slow_res_max_ms,
        1 if is_slow else 0,
        ua,
    )
    return HttpResponse(status=204)
