from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from accounts.auth_helpers import create_token
from store.api import _calculate_shipping_fcfa
from store.models import (
    Collection,
    CompanySettings,
    EditorialCampaign,
    Order,
    OrderItem,
    Product,
    ProductVariant,
)
from store.pdf_invoice import generate_order_invoice_pdf

User = get_user_model()


class StoreCoreFeaturesTestCase(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin = User.objects.create_superuser(
            email="admin-test@etsle.ci",
            password="StrongPassword123!",
            first_name="Admin",
            last_name="ETSLE",
        )
        self.customer = User.objects.create_user(
            email="client-test@etsle.ci",
            password="StrongPassword123!",
            first_name="Aya",
            last_name="Kouassi",
        )
        self.admin_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {create_token(self.admin.id)}"
        }
        self.customer_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {create_token(self.customer.id)}"
        }

        self.collection = Collection.objects.create(
            name="Streetwear",
            slug="streetwear",
            code="01 — STREETWEAR",
            is_active=True,
        )
        self.product = Product.objects.create(
            collection=self.collection,
            category="STREETWEAR",
            name="Hoodie Architectural 540 GSM",
            slug="hoodie-architectural-540",
            sku="ETSLE-TEST-001",
            price_fcfa=65000,
            compare_at_price_fcfa=85000,
            is_active=True,
        )
        self.variant = ProductVariant.objects.create(
            product=self.product,
            size="L",
            color_name="Obsidian Black",
            color_hex="#080808",
            stock=12,
            sku_variant="ETSLE-TEST-001-L",
        )

    def test_dynamic_shipping_config_from_company_settings(self):
        cfg = CompanySettings.get_solo()
        cfg.shipping_free_threshold_fcfa = 150000
        cfg.shipping_abidjan_center_fcfa = 2500
        cfg.shipping_abidjan_periphery_fcfa = 3500
        cfg.shipping_interior_fcfa = 6000
        cfg.shipping_periphery_communes = "yopougon,abobo,bingerville"
        cfg.save()

        self.assertEqual(_calculate_shipping_fcfa("ABIDJAN", "Abidjan", "Cocody", 50000), 2500)
        self.assertEqual(_calculate_shipping_fcfa("ABIDJAN", "Abidjan", "Yopougon", 50000), 3500)
        self.assertEqual(_calculate_shipping_fcfa("ABIDJAN", "Abidjan", "Cocody", 160000), 0)
        self.assertEqual(_calculate_shipping_fcfa("INTERIEUR", "Bouaké", "Centre", 200000), 6000)

    def test_pagination_limit_enforced_server_side(self):
        ok_resp = self.client.get("/api/v1/products?limit=20&offset=0")
        self.assertEqual(ok_resp.status_code, 200)
        self.assertEqual(len(ok_resp.json()), 1)

        bad_resp = self.client.get("/api/v1/products?limit=101")
        self.assertEqual(bad_resp.status_code, 422)

    def test_pdf_invoice_generation_and_access_control(self):
        order = Order.objects.create(
            order_number="ETSLE-TEST-9001",
            user=self.customer,
            email=self.customer.email,
            full_name="Aya Kouassi",
            phone="+2250700000000",
            city="Abidjan",
            commune="Cocody",
            address_details="Riviera Golf",
            subtotal_fcfa=65000,
            shipping_fee_fcfa=2000,
            total_fcfa=67000,
            carrier_name="Coursier ETSLE",
            tracking_number="TRK-CI-7788",
        )
        OrderItem.objects.create(
            order=order,
            product=self.product,
            variant=self.variant,
            product_name=self.product.name,
            product_slug=self.product.slug,
            size="L",
            color_name="Obsidian Black",
            unit_price_fcfa=65000,
            quantity=1,
            subtotal_fcfa=65000,
        )

        # Direct PDF generator check
        raw_pdf = generate_order_invoice_pdf(
            order={
                "order_number": order.order_number,
                "full_name": order.full_name,
                "email": order.email,
                "phone": order.phone,
                "city": order.city,
                "commune": order.commune,
                "address": order.address_details,
                "subtotal_fcfa": 65000,
                "shipping_fee_fcfa": 2000,
                "total_fcfa": 67000,
                "status": "CONFIRMED",
                "payment_status": "PAID",
                "payment_method": "WAVE",
                "tracking_number": order.tracking_number,
                "carrier_name": order.carrier_name,
            },
            items=[
                {
                    "product_name": self.product.name,
                    "size": "L",
                    "color_name": "Obsidian Black",
                    "quantity": 1,
                    "unit_price_fcfa": 65000,
                    "line_total_fcfa": 65000,
                }
            ],
            company={"company_name": "ETSLE"},
        )
        self.assertTrue(raw_pdf.startswith(b"%PDF-1.4"))
        self.assertIn(b"%%EOF", raw_pdf)

        # Unauthenticated request without email must be denied (403)
        denied = self.client.get(f"/api/v1/orders/{order.order_number}/invoice")
        self.assertEqual(denied.status_code, 403)

        # Authenticated owner can download PDF
        allowed = self.client.get(
            f"/api/v1/orders/{order.order_number}/invoice", **self.customer_headers
        )
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(allowed["Content-Type"], "application/pdf")
        self.assertTrue(allowed.content.startswith(b"%PDF-1.4"))

        # Guest with matching email can download PDF
        guest_ok = self.client.get(
            f"/api/v1/orders/{order.order_number}/invoice?email={self.customer.email}"
        )
        self.assertEqual(guest_ok.status_code, 200)

    def test_admin_csv_exports_require_auth_and_return_csv(self):
        for endpoint in (
            "/api/v1/v-ctrl-x9k/export/orders.csv",
            "/api/v1/v-ctrl-x9k/export/inventory.csv",
            "/api/v1/v-ctrl-x9k/export/customers.csv",
        ):
            unauth = self.client.get(endpoint)
            self.assertEqual(unauth.status_code, 401)

            non_admin = self.client.get(endpoint, **self.customer_headers)
            self.assertIn(non_admin.status_code, (401, 403))

            ok = self.client.get(endpoint, **self.admin_headers)
            self.assertEqual(ok.status_code, 200)
            self.assertIn("text/csv", ok["Content-Type"])

    def test_editorial_campaign_with_video_url(self):
        EditorialCampaign.objects.create(
            collection=self.collection,
            code="CAMPAGNE 01",
            title="Obsidian Monolith",
            slug="obsidian-monolith",
            season="AW 2026",
            cover_image="https://example.com/cover.jpg",
            video_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            is_active=True,
        )
        resp = self.client.get("/api/v1/editorial-campaigns")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["video_url"], "https://www.youtube.com/watch?v=dQw4w9WgXcQ")

    def test_order_idempotency_cgv_and_pending_expiration(self):
        import json
        from datetime import timedelta
        from django.core.management import call_command
        from django.utils import timezone
        from store.models import PaymentMethodConfig

        PaymentMethodConfig.objects.create(
            code="WAVE", name="Wave CI", description="Paiement Wave", is_active=True
        )
        payload = {
            "email": "idem-client@etsle.ci",
            "full_name": "Kouadio Marc",
            "phone": "+2250701020304",
            "delivery_zone_type": "ABIDJAN",
            "city": "Abidjan",
            "commune": "Cocody",
            "address_details": "Riviera Palmeraie",
            "payment_method": "WAVE",
            "cgv_accepted": True,
            "cgv_version": "2026.1",
            "items": [
                {
                    "product_id": str(self.product.uid),
                    "variant_id": str(self.variant.uid),
                    "size": "L",
                    "color_name": "Obsidian Black",
                    "quantity": 2,
                }
            ],
        }
        idem_headers = {"HTTP_IDEMPOTENCY_KEY": "etsle-test-idem-key-12345"}
        r1 = self.client.post(
            "/api/v1/orders",
            data=json.dumps(payload),
            content_type="application/json",
            **idem_headers,
        )
        self.assertEqual(r1.status_code, 201)
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.stock, 10)  # 12 - 2

        # Rejeu avec la même Idempotency-Key -> même commande, stock inchangé (10)
        r2 = self.client.post(
            "/api/v1/orders",
            data=json.dumps(payload),
            content_type="application/json",
            **idem_headers,
        )
        self.assertEqual(r2.status_code, 201)
        self.assertEqual(r1.json()["order_number"], r2.json()["order_number"])
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.stock, 10)

        # Vérifier la journalisation CGV + expiration automatique d'une commande PENDING > 30 min
        ord_obj = Order.objects.get(order_number=r1.json()["order_number"])
        self.assertIsNotNone(ord_obj.cgv_accepted_at)
        self.assertEqual(ord_obj.cgv_version, "2026.1")

        Order.objects.filter(id=ord_obj.id).update(
            status=Order.StatusChoices.PENDING,
            payment_status=Order.PaymentStatusChoices.PENDING,
            created_at=timezone.now() - timedelta(minutes=45),
        )
        call_command("expire_pending_orders", minutes=30)
        ord_obj.refresh_from_db()
        self.variant.refresh_from_db()
        self.assertEqual(ord_obj.status, Order.StatusChoices.CANCELLED)
        self.assertEqual(self.variant.stock, 12)  # Stock restauré !
