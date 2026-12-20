from django.db import connection
from django.http import JsonResponse


def healthz(request):
    """Lightweight liveness probe (zero DB hit, no redirects)."""
    resp = JsonResponse({"status": "ok", "service": "cashcenter"})
    resp["Cache-Control"] = "no-store"
    return resp


def readyz(request):
    """Readiness & failover probe verifying live PostgreSQL connectivity."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:
        resp = JsonResponse(
            {"status": "error", "service": "cashcenter", "db": "unavailable"},
            status=503,
        )
        resp["Cache-Control"] = "no-store"
        return resp

    resp = JsonResponse({"status": "ok", "service": "cashcenter", "db": "ok"})
    resp["Cache-Control"] = "no-store"
    return resp
