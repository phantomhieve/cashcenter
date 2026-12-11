import sys
from django.core.cache import cache
from .models import FinancialYear

FY_LIST_CACHE_KEY = 'fy_all_list'
FY_LIST_CACHE_TTL = 300


def financial_year_context(request):
    """Context processor to add financial year data to all templates."""
    context = {}
    if request.user.is_authenticated:
        use_cache = "test" not in sys.argv
        fys = cache.get(FY_LIST_CACHE_KEY) if use_cache else None
        if fys is None:
            fys = list(FinancialYear.objects.all())
            if use_cache:
                cache.set(FY_LIST_CACHE_KEY, fys, FY_LIST_CACHE_TTL)
        context['financial_years'] = fys
        context['current_financial_year'] = getattr(request, 'financial_year', None)
    return context
