import json
import logging
from urllib.parse import urlparse, urlunparse
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.hashers import check_password, make_password
from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods
from .forms import FinancialPasswordChangeForm
from .models import FinancialYear

logger = logging.getLogger(__name__)

FY_RATE_LIMIT_MAX_ATTEMPTS = 5
FY_RATE_LIMIT_WINDOW_SECONDS = 300


def _client_ip(request):
    xff = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if xff:
        return xff.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR', 'unknown')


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
