import sys
from django.core.cache import cache
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.utils import timezone
from .models import FinancialYear

FY_CACHE_TTL = 300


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
