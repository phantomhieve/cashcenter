from datetime import date

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

from core.models import FinancialYear
from ledger.models import LedgerData
from ledger_base.models import LedgerDataBase
from orderlist.models import Fulfillment, Order
from ratelist.models import RatelistData, RatelistDataHelper
from stock.models import StockData


class LedgerPerfAndSecurityTests(TestCase):
    def setUp(self):
        self.fy = FinancialYear.objects.create(
            start_date=date(2025, 4, 1),
            end_date=date(2026, 3, 31),
        )
        self.staff_a = User.objects.create_user(
            username="staff_a", password="password123", is_staff=True
        )
        self.staff_b = User.objects.create_user(
            username="staff_b", password="password123", is_staff=True
        )
        self.non_staff = User.objects.create_user(
            username="worker", password="password123", is_staff=False
        )
        self.ledger_a = LedgerData.objects.create(
            user=self.staff_a,
            financial_year=self.fy,
            l_r_no="LR-100",
            supplier="Alpha Mills",
            item="Cotton",
            bill_ammount=1200.0,
            pcs_mtr=10.0,
            frieght=100.0,
        )
        self.ledger_b = LedgerData.objects.create(
            user=self.staff_b,
            financial_year=self.fy,
            l_r_no="LR-200",
            supplier="Beta Mills",
            item="Rayon",
            bill_ammount=2500.0,
            pcs_mtr=20.0,
            frieght=100.0,
        )
        self.client_a = Client()
        self.client_a.force_login(self.staff_a)
        self.client_b = Client()
        self.client_b.force_login(self.staff_b)

    def test_autocomplete_rejects_disallowed_fields_and_requires_staff(self):
        resp = self.client_a.get(
            reverse("autocomplete"), {"q": "pbkdf2", "field": "user__password"}
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), [])

        non_staff_client = Client()
        non_staff_client.force_login(self.non_staff)
        resp_non_staff = non_staff_client.get(
            reverse("autocomplete"), {"q": "Alpha", "field": "supplier"}
        )
        self.assertEqual(resp_non_staff.status_code, 302)

        ok_resp = self.client_a.get(
            reverse("autocomplete"), {"q": "Alpha", "field": "supplier"}
        )
        self.assertEqual(ok_resp.status_code, 200)
        self.assertEqual(ok_resp.json(), ["Alpha Mills"])

    def test_ledger_delete_requires_post_and_owner_scope(self):
        url = reverse("ledger_delete", args=[self.ledger_a.id])
        self.assertEqual(self.client_a.get(url).status_code, 405)
        self.assertEqual(self.client_b.post(url).status_code, 404)
        self.assertTrue(LedgerData.objects.filter(id=self.ledger_a.id).exists())

        resp = self.client_a.post(url)
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(LedgerData.objects.filter(id=self.ledger_a.id).exists())

    def test_ledger_list_total_with_columns_filter_uses_sql_sum(self):
        resp = self.client_a.get(
            reverse("ledger_list"),
            {"columns": ["l_r_no", "bill_ammount"]},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["total"], 1200.0)


class CrossAppPerfAndSecurityTests(TestCase):
    def setUp(self):
        self.fy = FinancialYear.objects.create(
            start_date=date(2025, 4, 1),
            end_date=date(2026, 3, 31),
        )
        self.staff_a = User.objects.create_user(
            username="owner_a", password="password123", is_staff=True
        )
        self.staff_b = User.objects.create_user(
            username="owner_b", password="password123", is_staff=True
        )
        self.client_a = Client()
        self.client_a.force_login(self.staff_a)
        self.client_b = Client()
        self.client_b.force_login(self.staff_b)

    def test_ledger_base_delete_and_approve_require_post_and_scope(self):
        lb = LedgerDataBase.objects.create(user=self.staff_a, l_r_no="BASE-1")
        del_url = reverse("ledger_base_delete", args=[lb.id])
        app_url = reverse("ledger_base_approve", args=[lb.id])
        self.assertEqual(self.client_a.get(del_url).status_code, 405)
        self.assertEqual(self.client_a.get(app_url).status_code, 405)
        self.assertEqual(self.client_b.post(del_url).status_code, 404)
        self.assertEqual(self.client_b.post(app_url).status_code, 404)

    def test_orderlist_annotation_and_delete_idor(self):
        order = Order.objects.create(
            user=self.staff_a,
            financial_year=self.fy,
            order_number="ORD-1",
            company_name="Acme",
            item="Silk",
            num_parcels=10,
            order_date=date(2025, 5, 1),
        )
        Fulfillment.objects.create(order=order, date=date(2025, 5, 2), quantity=4)
        resp = self.client_a.get(reverse("order_list"))
        self.assertEqual(resp.status_code, 200)
        listed_order = resp.context["object_list"][0]
        self.assertEqual(listed_order.fulfilled_parcels, 4)

        del_url = reverse("order_delete", args=[order.id])
        self.assertEqual(self.client_a.get(del_url).status_code, 405)
        self.assertEqual(self.client_b.post(del_url).status_code, 404)

    def test_ratelist_subquery_annotation_and_idor(self):
        rl = RatelistData.objects.create(
            user=self.staff_a,
            financial_year=self.fy,
            category="Fabric",
            item="Cotton 60s",
            company="Mill X",
        )
        RatelistDataHelper.objects.create(
            ratelistdata=rl,
            p_price=100.0,
            p_date=date(2025, 5, 1),
            s_price=120.0,
            s_date=date(2025, 5, 2),
        )
        resp = self.client_a.get(reverse("ratelist_list"))
        self.assertEqual(resp.status_code, 200)
        listed_rl = resp.context["object_list"][0]
        self.assertEqual(listed_rl.latest_s_price, 120.0)
        self.assertEqual(listed_rl.latest_p_price, 100.0)

        self.assertEqual(
            self.client_b.get(reverse("ratelist_update", args=[rl.id])).status_code, 404
        )
        del_url = reverse("ratelist_delete", args=[rl.id])
        self.assertEqual(self.client_a.get(del_url).status_code, 405)
        self.assertEqual(self.client_b.post(del_url).status_code, 404)

    def test_stock_autocomplete_whitelist_and_delete_idor(self):
        stock = StockData.objects.create(
            user=self.staff_a,
            financial_year=self.fy,
            category="Cotton",
            company="Mill Y",
            item="Poplin",
            hsn="5208",
            pcs_mtr=50.0,
            rate=90.0,
        )
        resp = self.client_a.get(
            reverse("stock_autocomplete"), {"q": "pbkdf2", "field": "user__password"}
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), [])

        del_url = reverse("stock_delete", args=[stock.id])
        self.assertEqual(self.client_a.get(del_url).status_code, 405)
        self.assertEqual(self.client_b.post(del_url).status_code, 404)
