import logging
import re
import sys
import time
from django.core.cache import cache
from django.db import connection
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.utils import timezone
from .models import FinancialYear

perf_logger = logging.getLogger('cashcenter.perf')

FY_CACHE_TTL = 300
SLOW_TOTAL_MS = 250.0
SLOW_DB_MS = 100.0
SLOW_DB_QUERIES = 20
_QUIET_PATHS = frozenset({'/core/perf-beacon/', '/healthz', '/healthz/', '/readyz', '/readyz/'})
_LOG_UNSAFE_RE = re.compile(r'[\r\n\t\x00-\x1f\x7f"\\]+')


def _clean_log_val(val, max_len=120, allow_spaces=False):
    if not val:
        return '-'
    cleaned = _LOG_UNSAFE_RE.sub(' ', str(val)).strip()
    if not allow_spaces:
        cleaned = re.sub(r'\s+', '_', cleaned)
    return cleaned[:max_len] or '-'


def _request_ip(request):
    cf_ip = request.META.get('HTTP_CF_CONNECTING_IP', '')
    if cf_ip:
        return _clean_log_val(cf_ip, 64)
    real_ip = request.META.get('HTTP_X_REAL_IP', '')
    if real_ip:
        return _clean_log_val(real_ip, 64)
    xff = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if xff:
        return _clean_log_val(xff.split(',')[0].strip(), 64)
    return _clean_log_val(request.META.get('REMOTE_ADDR', ''), 64)


class RequestTimingMiddleware:
    """Measure per-request wall time, thread CPU time, DB time/count, and emit Server-Timing + structured perf logs."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path
        if path.startswith('/static/'):
            return self.get_response(request)

        db_stats = {'count': 0, 'ms': 0.0, 'max_ms': 0.0}

        def _db_timer(execute, sql, params, many, context):
            t0 = time.perf_counter()
            try:
                return execute(sql, params, many, context)
            finally:
                dt_ms = (time.perf_counter() - t0) * 1000.0
                db_stats['count'] += 1
                db_stats['ms'] += dt_ms
                if dt_ms > db_stats['max_ms']:
                    db_stats['max_ms'] = dt_ms

        wall_start = time.perf_counter()
        cpu_start = time.thread_time()
        status_code = 500
        try:
            with connection.execute_wrapper(_db_timer):
                response = self.get_response(request)
            status_code = response.status_code
        finally:
            total_ms = (time.perf_counter() - wall_start) * 1000.0
            cpu_ms = (time.thread_time() - cpu_start) * 1000.0
            db_ms = db_stats['ms']
            wait_ms = max(0.0, total_ms - cpu_ms - db_ms)

            is_slow = (
                total_ms >= SLOW_TOTAL_MS
                or db_ms >= SLOW_DB_MS
                or db_stats['count'] >= SLOW_DB_QUERIES
                or status_code >= 500
            )
            if path not in _QUIET_PATHS or is_slow:
                user_obj = getattr(request, 'user', None)
                username = (
                    _clean_log_val(user_obj.get_username(), 48)
                    if user_obj is not None and getattr(user_obj, 'is_authenticated', False)
                    else 'anon'
                )
                rm = getattr(request, 'resolver_match', None)
                view_name = _clean_log_val(rm.view_name if rm else '-', 64)
                fy = getattr(request, 'financial_year', None)
                fy_id = getattr(fy, 'id', '-') if fy is not None else '-'
                cf_ray = _clean_log_val(request.META.get('HTTP_CF_RAY', ''), 48)

                log_fn = perf_logger.warning if is_slow else perf_logger.info
                log_fn(
                    'event=req method=%s path="%s" view=%s status=%d user=%s ip=%s cf_ray=%s '
                    'fy=%s total_ms=%.1f cpu_ms=%.1f db_ms=%.1f wait_ms=%.1f db_q=%d db_max_ms=%.1f slow=%d',
                    _clean_log_val(request.method, 10),
                    _clean_log_val(path, 120, allow_spaces=True),
                    view_name,
                    status_code,
                    username,
                    _request_ip(request),
                    cf_ray,
                    fy_id,
                    total_ms,
                    cpu_ms,
                    db_ms,
                    wait_ms,
                    db_stats['count'],
                    db_stats['max_ms'],
                    1 if is_slow else 0,
                )

        if hasattr(response, '__setitem__') and path != '/core/perf-beacon/':
            response['Server-Timing'] = (
                f'django;dur={total_ms:.1f}, '
                f'db;dur={db_ms:.1f};desc="{db_stats["count"]}q", '
                f'cpu;dur={cpu_ms:.1f}, '
                f'wait;dur={wait_ms:.1f}'
            )
        return response


def _use_fy_cache() -> bool:
    return "test" not in sys.argv


@receiver([post_save, post_delete], sender=FinancialYear)
def _invalidate_fy_cache(sender, instance, **kwargs):
    cache.delete_many([
        f'fy_obj:{instance.pk}',
        f'fy_default:{timezone.now().date().isoformat()}',
        'fy_all_list',
    ])


class FinancialYearMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated:
            fy_id = request.session.get('financial_year_id')
            if fy_id:
                cache_key = f'fy_obj:{fy_id}'
                fy = cache.get(cache_key) if _use_fy_cache() else None
                if fy is None:
                    try:
                        fy = FinancialYear.objects.get(id=fy_id)
                        if _use_fy_cache():
                            cache.set(cache_key, fy, FY_CACHE_TTL)
                    except FinancialYear.DoesNotExist:
                        fy = None
                if fy is not None:
                    request.financial_year = fy
                else:
                    self._set_default(request)
            else:
                self._set_default(request)
        else:
            request.financial_year = None

        return self.get_response(request)

    def _set_default(self, request):
        today = timezone.now().date()
        cache_key = f'fy_default:{today.isoformat()}'
        fy = cache.get(cache_key) if _use_fy_cache() else None
        if fy is None:
            fy = FinancialYear.objects.filter(
                start_date__lte=today, end_date__gte=today
            ).first()
            if not fy:
                fy = FinancialYear.objects.first()
            if fy is not None and _use_fy_cache():
                cache.set(cache_key, fy, FY_CACHE_TTL)

        request.financial_year = fy
        request.session['financial_year_id'] = fy.id if fy else None
