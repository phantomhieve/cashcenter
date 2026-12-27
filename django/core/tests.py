from datetime import date
import json
import logging
import re
from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import Client, TestCase
from django.urls import reverse
from .forms import FinancialPasswordChangeForm
from .models import FinancialYear, UserProfile
from .views import _verify_fy_password


class FinancialPasswordSecurityTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username="fyuser", password="password123", is_staff=True)
        self.fy = FinancialYear.objects.create(start_date=date(2026, 4, 1), end_date=date(2027, 3, 31))
        self.client = Client()
        self.client.login(username="fyuser", password="password123")

    def test_new_profile_has_empty_default_password_and_rejects_admin(self):
        self.assertEqual(self.user.profile.financial_year_password, "")
        self.assertFalse(_verify_fy_password(self.user, "admin"))
        self.assertFalse(_verify_fy_password(self.user, ""))

    def test_plaintext_fallback_removed(self):
        self.user.profile.financial_year_password = "legacy_plaintext_pw"
        self.user.profile.save()
        self.assertFalse(_verify_fy_password(self.user, "legacy_plaintext_pw"))

        self.user.profile.financial_year_password = make_password("StrongPass123")
        self.user.profile.save()
        self.assertTrue(_verify_fy_password(self.user, "StrongPass123"))
        self.assertFalse(_verify_fy_password(self.user, "WrongPass"))

    def test_verify_financial_password_rate_limit(self):
        self.user.profile.financial_year_password = make_password("StrongPass123")
        self.user.profile.save()
        url = reverse("verify_financial_password")

        for _ in range(5):
            resp = self.client.post(
                url,
                data=json.dumps({"password": "wrong"}),
                content_type="application/json",
            )
            self.assertEqual(resp.status_code, 200)
            self.assertFalse(resp.json()["success"])

        # 6th attempt must be rate-limited
        resp = self.client.post(
            url,
            data=json.dumps({"password": "StrongPass123"}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 429)

    def test_change_financial_password_form_enforces_min_length(self):
        self.user.profile.financial_year_password = make_password("OldPass123")
        self.user.profile.save()
        form = FinancialPasswordChangeForm(
            self.user,
            data={
                "old_password": "OldPass123",
                "new_password": "short",
                "confirm_password": "short",
            },
        )
        self.assertFalse(form.is_valid())
        self.assertIn("new_password", form.errors)


class PerfObservabilityTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username="perfuser", password="password123", is_staff=True)
        self.fy = FinancialYear.objects.create(start_date=date(2026, 4, 1), end_date=date(2027, 3, 31))
        self.client = Client()
        self.client.login(username="perfuser", password="password123")

    def test_request_timing_middleware_emits_server_timing_and_logs(self):
        with self.assertLogs("cashcenter.perf", level="INFO") as cm:
            resp = self.client.get(reverse("ledger_list"), HTTP_CF_RAY="abc123-DEL")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Server-Timing", resp)
        self.assertIn("django;dur=", resp["Server-Timing"])
        self.assertIn("db;dur=", resp["Server-Timing"])
        self.assertIn("cpu;dur=", resp["Server-Timing"])
        self.assertIn("wait;dur=", resp["Server-Timing"])
        self.assertTrue(any("cf_ray=abc123-DEL" in line and "db_q=" in line for line in cm.output))

    def test_perf_beacon_requires_auth_and_logs_metrics(self):
        url = reverse("perf_beacon")
        anon = Client()
        resp = anon.post(url, data="{}", content_type="application/json")
        self.assertEqual(resp.status_code, 302)

        payload = {
            "path": "/ledger/",
            "nav_type": "navigate",
            "proto": "h2",
            "dns_ms": 12,
            "tcp_ms": 18,
            "tls_ms": 35,
            "ttfb_ms": 140,
            "download_ms": 15,
            "dom_ms": 420,
            "load_ms": 880,
            "fcp_ms": 310,
            "transfer_kb": 18,
            "res_count": 14,
            "slow_res": 1,
            "slow_res_max_ms": 620,
        }
        with self.assertLogs("cashcenter.rum", level="INFO") as cm:
            resp = self.client.post(url, data=json.dumps(payload), content_type="application/json")
        self.assertEqual(resp.status_code, 204)
        self.assertTrue(any('path="/ledger/"' in line and "load_ms=880" in line for line in cm.output))

    def test_perf_beacon_rejects_oversized_and_rate_limits(self):
        url = reverse("perf_beacon")
        resp = self.client.post(url, data="x" * 3000, content_type="application/json")
        self.assertEqual(resp.status_code, 400)

        cache.set(f"rum_rl:{self.user.pk}:127.0.0.1", 60, timeout=60)
        resp = self.client.post(url, data="{}", content_type="application/json")
        self.assertEqual(resp.status_code, 429)

    def _assert_pure_logfmt(self, record):
        fmt_cfg = settings.LOGGING["formatters"]["perf"]
        formatter = logging.Formatter(fmt=fmt_cfg["format"], datefmt=fmt_cfg["datefmt"])
        line = formatter.format(record)
        pair = r'[a-zA-Z_][a-zA-Z0-9_]*=(?:"[^"\\]*"|[^\s"\\]+)'
        token_re = re.compile(rf'^{pair}(?: +{pair})*$')
        self.assertRegex(line, token_re, f"Not pure logfmt: {line}")
        return line

    def test_perf_and_rum_emit_pure_logfmt_and_sanitize_quotes(self):
        with self.assertLogs("cashcenter.perf", level="INFO") as cm:
            resp = self.client.get(
                reverse("ledger_list"),
                HTTP_CF_RAY='ray"123\\abc',
            )
        self.assertEqual(resp.status_code, 200)
        perf_line = self._assert_pure_logfmt(cm.records[0])
        self.assertIn("logger=cashcenter.perf ", perf_line)
        self.assertIn("event=req ", perf_line)
        self.assertNotIn('\\', perf_line)

        payload = {
            "path": '/ledger/"quoted"\\test',
            "nav_type": "navigate",
            "proto": "h2",
            "ttfb_ms": 120,
            "load_ms": 450,
        }
        with self.assertLogs("cashcenter.rum", level="INFO") as cm:
            resp = self.client.post(
                reverse("perf_beacon"),
                data=json.dumps(payload),
                content_type="application/json",
                HTTP_USER_AGENT='Mozilla/5.0 "Evil"\\Agent',
                HTTP_CF_RAY='rum"ray\\1',
            )
        self.assertEqual(resp.status_code, 204)
        rum_line = self._assert_pure_logfmt(cm.records[0])
        self.assertIn("logger=cashcenter.rum ", rum_line)
        self.assertIn("event=rum ", rum_line)
        self.assertIn('path="/ledger/quotedtest"', rum_line)
        self.assertNotIn('\\', rum_line)

    def test_cf_connecting_ip_takes_precedence(self):
        headers = {
            "HTTP_CF_CONNECTING_IP": "203.0.113.42",
            "HTTP_X_REAL_IP": "10.42.0.15",
            "HTTP_X_FORWARDED_FOR": "10.42.0.16, 10.42.0.17",
            "REMOTE_ADDR": "10.42.0.18",
        }
        with self.assertLogs("cashcenter.perf", level="INFO") as cm:
            resp = self.client.get(reverse("ledger_list"), **headers)
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(any("ip=203.0.113.42 " in line for line in cm.output))

        with self.assertLogs("cashcenter.rum", level="INFO") as cm:
            resp = self.client.post(
                reverse("perf_beacon"),
                data=json.dumps({"path": "/ledger/", "load_ms": 200}),
                content_type="application/json",
                **headers,
            )
        self.assertEqual(resp.status_code, 204)
        self.assertTrue(any("ip=203.0.113.42 " in line for line in cm.output))

    def test_healthy_probes_suppress_perf_logs(self):
        with self.assertNoLogs("cashcenter.perf", level="INFO"):
            resp_h = self.client.get("/healthz")
            resp_r = self.client.get("/readyz")
        self.assertEqual(resp_h.status_code, 200)
        self.assertEqual(resp_r.status_code, 200)
