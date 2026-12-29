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

    def test_jeko_payment_session_and_webhook_hmac(self):
        import hashlib
        import hmac
        import json
        import os
        from unittest.mock import MagicMock, patch
        from store.payments import init_payment_session, verify_jeko_signature

        # 1. Sans clés -> fallback SANDBOX propre
        with patch.dict(
            os.environ,
            {"JEKO_API_KEY": "", "JEKO_API_KEY_ID": "", "JEKO_STORE_ID": ""},
            clear=False,
        ):
            res_sbx = init_payment_session(
                payment_method="WAVE",
                order_number="ETSLE-JEKO-001",
                amount_fcfa=50000,
                customer_name="Aya Kouassi",
                customer_email="client@etsle.ci",
                customer_phone="+2250700000000",
            )
            self.assertEqual(res_sbx["mode"], "SANDBOX")
            self.assertEqual(res_sbx["checkout_url"], "")

        # 2. Avec clés -> appel POST https://api.jeko.africa/partner_api/payment_requests
        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps(
            {
                "id": "jeko-pr-999",
                "redirectUrl": "https://pay.jeko.africa/checkout/jeko-pr-999",
            }
        ).encode("utf-8")
        mock_resp.__enter__.return_value = mock_resp

        with patch.dict(
            os.environ,
            {
                "JEKO_API_KEY": "test_secret_key",
                "JEKO_API_KEY_ID": "test_key_id",
                "JEKO_STORE_ID": "59ae202a-f583-4a15-970f-9e99bd1e0baa",
                "JEKO_WEBHOOK_SECRET": "whsec_jeko_super_secret",
            },
            clear=False,
        ):
            with patch("urllib.request.urlopen", return_value=mock_resp) as mock_open:
                res_live = init_payment_session(
                    payment_method="WAVE",
                    order_number="ETSLE-JEKO-002",
                    amount_fcfa=50000,
                    customer_name="Aya Kouassi",
                    customer_email="client@etsle.ci",
                    customer_phone="+2250700000000",
                )
                self.assertEqual(res_live["mode"], "LIVE")
                self.assertEqual(
                    res_live["checkout_url"],
                    "https://pay.jeko.africa/checkout/jeko-pr-999",
                )
                req_obj = mock_open.call_args[0][0]
                self.assertEqual(
                    req_obj.full_url,
                    "https://api.jeko.africa/partner_api/payment_requests",
                )
                self.assertEqual(req_obj.get_header("X-api-key"), "test_secret_key")
                self.assertEqual(req_obj.get_header("X-api-key-id"), "test_key_id")
                sent = json.loads(req_obj.data.decode("utf-8"))
                self.assertEqual(sent["amountCents"], 5000000)
                self.assertEqual(sent["currency"], "XOF")
                self.assertEqual(sent["paymentDetails"]["data"]["paymentMethod"], "wave")

            # 3. Webhook Jèko : rejet signature invalide (401) puis validation HMAC-SHA256 (200)
            order = Order.objects.create(
                order_number="ETSLE-JEKO-WH-01",
                user=self.customer,
                email=self.customer.email,
                full_name="Aya Kouassi",
                phone="+2250700000000",
                city="Abidjan",
                commune="Cocody",
                address_details="Riviera Golf",
                subtotal_fcfa=50000,
                shipping_fee_fcfa=2000,
                total_fcfa=52000,
                status=Order.StatusChoices.PENDING,
                payment_status=Order.PaymentStatusChoices.PENDING,
            )
            body_bytes = json.dumps(
                {
                    "event": "payment_request.succeeded",
                    "data": {
                        "reference": order.order_number,
                        "status": "succeeded",
                        "currency": "XOF",
                        "amountCents": 5200000,  # 52 000 FCFA × 100
                    },
                }
            ).encode("utf-8")
            good_sig = hmac.new(
                b"whsec_jeko_super_secret", body_bytes, hashlib.sha256
            ).hexdigest()

            self.assertTrue(verify_jeko_signature(body_bytes, good_sig))
            self.assertFalse(verify_jeko_signature(body_bytes, "bad_signature"))

            bad_resp = self.client.post(
                "/api/v1/payments/webhook/jeko",
                data=body_bytes,
                content_type="application/json",
                HTTP_JEKO_SIGNATURE="invalid_sig",
            )
            self.assertEqual(bad_resp.status_code, 401)

            # 3b. Rejet si amountCents falsifié inférieur au total commande (400)
            underpaid_bytes = json.dumps(
                {
                    "event": "payment_request.succeeded",
                    "data": {
                        "reference": order.order_number,
                        "status": "succeeded",
                        "currency": "XOF",
                        "amountCents": 10000,  # 100 FCFA au lieu de 52 000 FCFA
                    },
                }
            ).encode("utf-8")
            underpaid_sig = hmac.new(
                b"whsec_jeko_super_secret", underpaid_bytes, hashlib.sha256
            ).hexdigest()
            underpaid_resp = self.client.post(
                "/api/v1/payments/webhook/jeko",
                data=underpaid_bytes,
                content_type="application/json",
                HTTP_JEKO_SIGNATURE=underpaid_sig,
                HTTP_JEKO_EVENT="payment_request.succeeded",
            )
            self.assertEqual(underpaid_resp.status_code, 400)

            ok_resp = self.client.post(
                "/api/v1/payments/webhook/jeko",
                data=body_bytes,
                content_type="application/json",
                HTTP_JEKO_SIGNATURE=good_sig,
                HTTP_JEKO_EVENT="payment_request.succeeded",
            )
            self.assertEqual(ok_resp.status_code, 200)
            order.refresh_from_db()
            self.assertEqual(order.payment_status, Order.PaymentStatusChoices.PAID)
            self.assertEqual(order.status, Order.StatusChoices.CONFIRMED)

            # 3c. Idempotence : un événement failed tardif ne rétrograde jamais une commande déjà PAID
            late_fail_bytes = json.dumps(
                {
                    "event": "payment_request.failed",
                    "data": {"reference": order.order_number, "status": "failed"},
                }
            ).encode("utf-8")
            late_fail_sig = hmac.new(
                b"whsec_jeko_super_secret", late_fail_bytes, hashlib.sha256
            ).hexdigest()
            replay_resp = self.client.post(
                "/api/v1/payments/webhook/jeko",
                data=late_fail_bytes,
                content_type="application/json",
                HTTP_JEKO_SIGNATURE=late_fail_sig,
                HTTP_JEKO_EVENT="payment_request.failed",
            )
            self.assertEqual(replay_resp.status_code, 200)
            order.refresh_from_db()
            self.assertEqual(order.payment_status, Order.PaymentStatusChoices.PAID)

    def test_product_subcategories_crud_rbac_and_set_null_safety(self):
        import json

        # 1. Non-admin / client bloqué (401/403) sur création sous-catégorie
        unauth = self.client.post(
            "/api/v1/v-ctrl-x9k/subcategories",
            data=json.dumps({"universe": "FOOTWEAR", "name": "Boots Combat"}),
            content_type="application/json",
        )
        self.assertIn(unauth.status_code, (401, 403))

        cust_resp = self.client.post(
            "/api/v1/v-ctrl-x9k/subcategories",
            data=json.dumps({"universe": "FOOTWEAR", "name": "Boots Combat"}),
            content_type="application/json",
            **self.customer_headers,
        )
        self.assertIn(cust_resp.status_code, (401, 403))

        # 2. Admin crée une sous-catégorie CLOTHING et y rattache le produit
        created = self.client.post(
            "/api/v1/v-ctrl-x9k/subcategories",
            data=json.dumps({"universe": "CLOTHING", "name": "Hoodies Lourds", "display_order": 1}),
            content_type="application/json",
            **self.admin_headers,
        )
        self.assertEqual(created.status_code, 201)
        sub_data = created.json()
        self.assertEqual(sub_data["universe"], "CLOTHING")
        self.assertEqual(sub_data["slug"], "hoodies-lourds")

        from store.models import ProductSubCategory
        sub_obj = ProductSubCategory.objects.get(uid=sub_data["id"])
        self.product.subcategory = sub_obj
        self.product.save(update_fields=["subcategory"])

        # 3. Filtrage public par subcategory_slug
        pub = self.client.get("/api/v1/products?subcategory_slug=hoodies-lourds")
        self.assertEqual(pub.status_code, 200)
        self.assertEqual(len(pub.json()), 1)
        self.assertEqual(pub.json()[0]["subcategory_name"], "Hoodies Lourds")

        # 4. Suppression sous-catégorie -> produit intact (SET_NULL), detached_products == 1
        del_resp = self.client.delete(
            f"/api/v1/v-ctrl-x9k/subcategories/{sub_data['id']}",
            **self.admin_headers,
        )
        self.assertEqual(del_resp.status_code, 200)
        self.assertEqual(del_resp.json()["detached_products"], 1)
        self.product.refresh_from_db()
        self.assertIsNone(self.product.subcategory_id)

    def test_2fa_local_svg_qr_and_recovery_codes(self):
        import base64
        import hashlib
        import hmac
        import json
        import struct
        import time

        setup_resp = self.client.post(
            "/api/v1/auth/2fa/setup",
            **self.customer_headers,
        )
        self.assertEqual(setup_resp.status_code, 200)
        setup_data = setup_resp.json()
        self.assertTrue(setup_data["qr_url"].startswith("data:image/svg+xml;base64,"))
        self.assertTrue(setup_data["otpauth_uri"].startswith("otpauth://totp/"))
        self.assertTrue(len(setup_data["secret"]) >= 16)

        # Calcul RFC 6238 indépendant (identique à Google Authenticator)
        key = base64.b32decode(setup_data["secret"].upper() + "=" * ((8 - len(setup_data["secret"]) % 8) % 8))
        counter = int(time.time() // 30)
        digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
        offset = digest[-1] & 0x0F
        code_int = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % 1000000
        totp_code = f"{code_int:06d}"

        enable_resp = self.client.post(
            "/api/v1/auth/2fa/enable",
            data=json.dumps({"code": totp_code}),
            content_type="application/json",
            **self.customer_headers,
        )
        self.assertEqual(enable_resp.status_code, 200)
        enable_data = enable_resp.json()
        self.assertTrue(enable_data["enabled"])
        self.assertEqual(len(enable_data["backup_codes"]), 6)

    def test_international_shipping_fee_and_free_threshold(self):
        from store.api import _calculate_shipping_fcfa
        from store.models import CompanySettings

        cfg, _ = CompanySettings.objects.get_or_create(pk=1)
        cfg.shipping_international_fcfa = 25000
        cfg.shipping_international_free_threshold_fcfa = 350000
        cfg.save()

        self.assertEqual(_calculate_shipping_fcfa("INTERNATIONAL", "Paris", "France", 100000), 25000)
        self.assertEqual(_calculate_shipping_fcfa("INTERNATIONAL", "Paris", "France", 350000), 0)

    def test_per_item_return_and_idempotent_coupon_avoir_flow(self):
        import json
        from store.models import Order, OrderItem, PromoCode

        order = Order.objects.create(
            user=self.customer,
            email=self.customer.email,
            full_name="Client Test",
            phone="+2250700000001",
            delivery_zone_type="ABIDJAN",
            city="Abidjan",
            commune="Cocody",
            address_details="Riviera 3",
            payment_method="WAVE",
            payment_status=Order.PaymentStatusChoices.PAID,
            status=Order.StatusChoices.DELIVERED,
            subtotal_fcfa=100000,
            shipping_fee_fcfa=2000,
            total_fcfa=102000,
        )
        item1 = OrderItem.objects.create(
            order=order,
            product=self.product,
            variant=self.variant,
            product_name="Veste Obsidian",
            product_slug=self.product.slug,
            size="L",
            color_name="Noir",
            unit_price_fcfa=50000,
            quantity=2,
            subtotal_fcfa=100000,
        )

        # 1. Anti-fraude : impossible de retourner plus que la quantité achetée
        bad_qty = self.client.post(
            f"/api/v1/orders/{order.order_number}/return-request",
            data=json.dumps({
                "request_type": "COUPON",
                "order_item_id": str(item1.uid),
                "quantity": 3,
                "reason": "Souhaite un Coupon Avoir",
            }),
            content_type="application/json",
            **self.customer_headers,
        )
        self.assertEqual(bad_qty.status_code, 400)

        # 2. Demande de retour d'un seul article (1 sur 2) contre Coupon Avoir
        rma_resp = self.client.post(
            f"/api/v1/orders/{order.order_number}/return-request",
            data=json.dumps({
                "request_type": "COUPON",
                "order_item_id": str(item1.uid),
                "quantity": 1,
                "reason": "Souhaite un Coupon Avoir",
            }),
            content_type="application/json",
            **self.customer_headers,
        )
        self.assertEqual(rma_resp.status_code, 201)
        rma_data = rma_resp.json()
        self.assertEqual(rma_data["request_type"], "COUPON")
        self.assertEqual(rma_data["quantity"], 1)
        self.assertEqual(rma_data["refund_amount_fcfa"], 50000)

        # 3. Admin émet le Coupon Avoir (test idempotence : 2 appels = même code unique)
        issue1 = self.client.post(
            f"/api/v1/v-ctrl-x9k/returns/{rma_data['id']}/issue-coupon",
            **self.admin_headers,
        )
        self.assertEqual(issue1.status_code, 200)
        coupon_code = issue1.json()["issued_coupon_code"]
        self.assertTrue(coupon_code.startswith("AVOIR-"))
        self.assertIn(issue1.json()["status"], ("APPROVED", "COMPLETED"))

        issue2 = self.client.post(
            f"/api/v1/v-ctrl-x9k/returns/{rma_data['id']}/issue-coupon",
            **self.admin_headers,
        )
        self.assertEqual(issue2.status_code, 200)
        self.assertEqual(issue2.json()["issued_coupon_code"], coupon_code)
        self.assertEqual(PromoCode.objects.filter(code=coupon_code).count(), 1)

        # 4. Le client peut utiliser ce Coupon Avoir au Checkout (validation API)
        # 4b. Sécurité : un invité non connecté ne peut pas utiliser le Coupon Avoir d'un client
        anon_check = self.client.post(
            "/api/v1/promos/validate",
            data=json.dumps({
                "code": coupon_code,
                "subtotal_fcfa": 80000,
                "shipping_fee_fcfa": 2000,
            }),
            content_type="application/json",
        )
        self.assertEqual(anon_check.status_code, 200)
        self.assertFalse(anon_check.json()["valid"])

        promo_check = self.client.post(
            "/api/v1/promos/validate",
            data=json.dumps({
                "code": coupon_code,
                "subtotal_fcfa": 80000,
                "shipping_fee_fcfa": 2000,
            }),
            content_type="application/json",
            **self.customer_headers,
        )
        self.assertEqual(promo_check.status_code, 200)
        self.assertTrue(promo_check.json()["valid"])
        self.assertEqual(promo_check.json()["discount_fcfa"], 50000)

        # 5. Anti-fraude mixte : impossible de demander un retour "commande complète" si un retour d'article existe déjà
        mixed_full = self.client.post(
            f"/api/v1/orders/{order.order_number}/return-request",
            data=json.dumps({
                "request_type": "COUPON",
                "reason": "Tentative double retour commande complète",
            }),
            content_type="application/json",
            **self.customer_headers,
        )
        self.assertEqual(mixed_full.status_code, 400)

        # 6. RBAC : un client ne peut pas émettre un Coupon Avoir admin (401/403)
        forged_issue = self.client.post(
            f"/api/v1/v-ctrl-x9k/returns/{rma_data['id']}/issue-coupon",
            **self.customer_headers,
        )
        self.assertIn(forged_issue.status_code, (401, 403))

        # 7. Prorata anti-fraude sur commande avec code promo (payé 80 000 au lieu de 100 000 => 1/2 article = 40 000)
        discounted_order = Order.objects.create(
            user=self.customer,
            email=self.customer.email,
            full_name="Client Promo",
            phone="+2250700000001",
            delivery_zone_type="ABIDJAN",
            city="Abidjan",
            commune="Cocody",
            address_details="Riviera 3",
            payment_method="WAVE",
            payment_status=Order.PaymentStatusChoices.PAID,
            status=Order.StatusChoices.DELIVERED,
            promo_code="VIP20",
            discount_fcfa=20000,
            subtotal_fcfa=100000,
            shipping_fee_fcfa=2000,
            total_fcfa=82000,
        )
        disc_item = OrderItem.objects.create(
            order=discounted_order,
            product=self.product,
            variant=self.variant,
            product_name="Veste Obsidian",
            product_slug=self.product.slug,
            size="L",
            color_name="Noir",
            unit_price_fcfa=50000,
            quantity=2,
            subtotal_fcfa=100000,
        )
        prorata_rma = self.client.post(
            f"/api/v1/orders/{discounted_order.order_number}/return-request",
            data=json.dumps({
                "request_type": "COUPON",
                "order_item_id": str(disc_item.uid),
                "quantity": 1,
                "reason": "Test prorata remise",
            }),
            content_type="application/json",
            **self.customer_headers,
        )
        self.assertEqual(prorata_rma.status_code, 201)
        self.assertEqual(prorata_rma.json()["refund_amount_fcfa"], 40000)

    def test_return_premises_reception_auto_coupon_and_cashout_security(self):
        import json
        from store.models import PromoCode

        order = Order.objects.create(
            user=self.customer,
            email=self.customer.email,
            full_name="Aya Kouassi",
            phone="+2250700000000",
            delivery_zone_type="ABIDJAN",
            city="Abidjan",
            commune="Cocody",
            address_details="Riviera Palmeraie",
            payment_method="COD",
            payment_status=Order.PaymentStatusChoices.PAID,
            status=Order.StatusChoices.DELIVERED,
            subtotal_fcfa=65000,
            shipping_fee_fcfa=2000,
            total_fcfa=67000,
        )
        oi = OrderItem.objects.create(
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

        # 1. Création demande retour client
        rma_resp = self.client.post(
            f"/api/v1/orders/{order.order_number}/return-request",
            data=json.dumps({
                "request_type": "COUPON",
                "order_item_id": str(oi.uid),
                "quantity": 1,
                "reason": "Article ne convient pas",
            }),
            content_type="application/json",
            **self.customer_headers,
        )
        self.assertEqual(rma_resp.status_code, 201)
        rma_id = rma_resp.json()["id"]
        self.assertFalse(rma_resp.json()["item_received_in_premises"])
        self.assertEqual(rma_resp.json()["issued_coupon_code"], "")

        # 2. Impossible de demander un retrait argent réel avant réception en locaux / émission coupon
        early_cashout = self.client.post(
            f"/api/v1/orders/my/returns/{rma_id}/request-cashout",
            data=json.dumps({
                "cashout_method": "WAVE",
                "cashout_account_name": "Aya Kouassi",
                "cashout_account_details": "+2250700000000",
            }),
            content_type="application/json",
            **self.customer_headers,
        )
        self.assertEqual(early_cashout.status_code, 400)

        # 3. Admin coche "Récupéré dans nos locaux" -> émission AUTOMATIQUE et idempotente du coupon avoir
        recv_1 = self.client.post(
            f"/api/v1/v-ctrl-x9k/returns/{rma_id}/mark-received",
            **self.admin_headers,
        )
        self.assertEqual(recv_1.status_code, 200)
        d1 = recv_1.json()
        self.assertTrue(d1["item_received_in_premises"])
        self.assertTrue(d1["issued_coupon_code"].startswith("AVOIR-"))
        self.assertEqual(d1["refund_amount_fcfa"], 65000)
        self.assertTrue(d1["coupon_is_active"])
        coupon_code = d1["issued_coupon_code"]

        # Idempotence : second appel ne recrée pas un deuxième coupon
        recv_2 = self.client.post(
            f"/api/v1/v-ctrl-x9k/returns/{rma_id}/mark-received",
            **self.admin_headers,
        )
        self.assertEqual(recv_2.status_code, 200)
        self.assertEqual(recv_2.json()["issued_coupon_code"], coupon_code)

        # 4. Client demande le retrait en argent réel -> coupon IMMÉDIATEMENT gelé (anti-double dépense)
        cashout_req = self.client.post(
            f"/api/v1/orders/my/returns/{rma_id}/request-cashout",
            data=json.dumps({
                "cashout_method": "WAVE",
                "cashout_account_name": "Aya Kouassi",
                "cashout_account_details": "+2250700000000",
            }),
            content_type="application/json",
            **self.customer_headers,
        )
        self.assertEqual(cashout_req.status_code, 200)
        self.assertEqual(cashout_req.json()["cashout_status"], "REQUESTED")
        self.assertFalse(cashout_req.json()["coupon_is_active"])
        self.assertFalse(PromoCode.objects.get(code=coupon_code).is_active)

        # 5. Si Admin REFUSE le retrait (ex: numéro erroné), le coupon est RÉACTIVÉ automatiquement
        reject_resp = self.client.patch(
            f"/api/v1/v-ctrl-x9k/returns/{rma_id}/cashout",
            data=json.dumps({
                "cashout_status": "REJECTED",
                "cashout_admin_note": "Numéro Wave introuvable",
            }),
            content_type="application/json",
            **self.admin_headers,
        )
        self.assertEqual(reject_resp.status_code, 200)
        self.assertEqual(reject_resp.json()["cashout_status"], "REJECTED")
        self.assertTrue(reject_resp.json()["coupon_is_active"])
        self.assertTrue(PromoCode.objects.get(code=coupon_code).is_active)

        # 6. Client re-soumet avec le bon numéro -> Admin valide -> Admin clôture TRANSFERRED avec référence
        cashout_req2 = self.client.post(
            f"/api/v1/orders/my/returns/{rma_id}/request-cashout",
            data=json.dumps({
                "cashout_method": "ORANGE_MONEY",
                "cashout_account_name": "Aya Kouassi",
                "cashout_account_details": "+2250701020304",
            }),
            content_type="application/json",
            **self.customer_headers,
        )
        self.assertEqual(cashout_req2.status_code, 200)
        self.assertEqual(cashout_req2.json()["cashout_status"], "REQUESTED")

        # TRANSFERRED sans référence doit être refusé (400)
        missing_ref = self.client.patch(
            f"/api/v1/v-ctrl-x9k/returns/{rma_id}/cashout",
            data=json.dumps({"cashout_status": "TRANSFERRED", "cashout_transfer_reference": ""}),
            content_type="application/json",
            **self.admin_headers,
        )
        self.assertEqual(missing_ref.status_code, 400)

        transferred = self.client.patch(
            f"/api/v1/v-ctrl-x9k/returns/{rma_id}/cashout",
            data=json.dumps({
                "cashout_status": "TRANSFERRED",
                "cashout_transfer_reference": "OM-TX-998877",
                "cashout_admin_note": "Virement Orange Money effectué",
            }),
            content_type="application/json",
            **self.admin_headers,
        )
        self.assertEqual(transferred.status_code, 200)
        self.assertEqual(transferred.json()["cashout_status"], "TRANSFERRED")
        self.assertEqual(transferred.json()["status"], "COMPLETED")
        self.assertFalse(PromoCode.objects.get(code=coupon_code).is_active)

    def test_bulk_restock_audit_and_auto_stock_alert_notification(self):
        import json
        from store.models import StockAlert
        from accounts.models import AuditLog

        # Mettre la variante en rupture (0) et inscrire un client sur StockAlert
        self.variant.stock = 0
        self.variant.save(update_fields=["stock"])
        alert = StockAlert.objects.create(
            product=self.product,
            size="L",
            email="waiting.client@etsle.ci",
            notified=False,
        )

        # Réapprovisionnement par lot (+10)
        res = self.client.post(
            "/api/v1/v-ctrl-x9k/inventory/bulk-restock",
            data=json.dumps({
                "variant_ids": [str(self.variant.uid)],
                "mode": "ADD",
                "quantity": 10,
                "reason": "Arrivage atelier test",
            }),
            content_type="application/json",
            **self.admin_headers,
        )
        self.assertEqual(res.status_code, 200)
        payload = res.json()
        self.assertEqual(payload["updated_count"], 1)
        self.assertEqual(payload["total_units_delta"], 10)
        self.assertEqual(payload["notified_alerts_count"], 1)

        self.variant.refresh_from_db()
        alert.refresh_from_db()
        self.assertEqual(self.variant.stock, 10)
        self.assertTrue(alert.notified)
        self.assertTrue(AuditLog.objects.filter(action="STOCK_BULK_RESTOCK").exists())

    def test_cod_revenue_accounting_and_cancel_restock(self):
        import json

        # 1. Commande COD créée en attente d'encaissement (payment_status=PENDING)
        cod_order = Order.objects.create(
            user=self.customer,
            email=self.customer.email,
            full_name="Aya COD",
            phone="+2250700000000",
            delivery_zone_type="ABIDJAN",
            city="Abidjan",
            commune="Cocody",
            address_details="Riviera",
            payment_method="COD",
            payment_status=Order.PaymentStatusChoices.PENDING,
            status=Order.StatusChoices.CONFIRMED,
            subtotal_fcfa=65000,
            shipping_fee_fcfa=2000,
            total_fcfa=67000,
        )
        OrderItem.objects.create(
            order=cod_order,
            product=self.product,
            variant=self.variant,
            product_name=self.product.name,
            product_slug=self.product.slug,
            size="L",
            color_name="Obsidian Black",
            unit_price_fcfa=65000,
            quantity=2,
            subtotal_fcfa=130000,
        )

        # Tant que PENDING : 0 FCFA en CA encaissé, 67 000 FCFA en attente d'encaissement
        dash_1 = self.client.get("/api/v1/auth/v-ctrl-x9k/dashboard", **self.admin_headers)
        self.assertEqual(dash_1.status_code, 200)
        self.assertEqual(dash_1.json()["total_revenue_fcfa"], 0)
        self.assertEqual(dash_1.json()["pending_revenue_fcfa"], 67000)

        # 2. Passage à DELIVERED -> payment_status passe automatiquement à PAID -> entre dans le CA encaissé
        deliv = self.client.patch(
            f"/api/v1/v-ctrl-x9k/orders/{cod_order.uid}/status",
            data=json.dumps({"status": "DELIVERED"}),
            content_type="application/json",
            **self.admin_headers,
        )
        self.assertEqual(deliv.status_code, 200)
        self.assertEqual(deliv.json()["payment_status"], "PAID")

        dash_2 = self.client.get("/api/v1/auth/v-ctrl-x9k/dashboard", **self.admin_headers)
        self.assertEqual(dash_2.json()["total_revenue_fcfa"], 67000)
        self.assertEqual(dash_2.json()["pending_revenue_fcfa"], 0)

        # 3. Annulation (CANCELLED) -> restaure atomiquement le stock (+2) une seule fois
        stock_before = self.variant.stock
        cancel_1 = self.client.patch(
            f"/api/v1/v-ctrl-x9k/orders/{cod_order.uid}/status",
            data=json.dumps({"status": "CANCELLED"}),
            content_type="application/json",
            **self.admin_headers,
        )
        self.assertEqual(cancel_1.status_code, 200)
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.stock, stock_before + 2)

        # Idempotence : annuler une 2e fois ne double-restaure pas le stock
        self.client.patch(
            f"/api/v1/v-ctrl-x9k/orders/{cod_order.uid}/status",
            data=json.dumps({"status": "CANCELLED"}),
            content_type="application/json",
            **self.admin_headers,
        )
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.stock, stock_before + 2)

    def test_promo_per_customer_limit_enforced_by_user_and_email(self):
        import json
        from store.models import PromoCode

        PromoCode.objects.create(
            code="ONCE10",
            description="10% unique par client",
            discount_type=PromoCode.DiscountTypeChoices.PERCENT,
            discount_value=10,
            max_uses=50,
            max_uses_per_customer=1,
            is_active=True,
        )

        # Client a déjà utilisé ONCE10 sur une commande non annulée
        Order.objects.create(
            user=self.customer,
            email=self.customer.email,
            full_name="Aya Promo",
            phone="+2250700000000",
            delivery_zone_type="ABIDJAN",
            city="Abidjan",
            commune="Cocody",
            address_details="Riviera",
            payment_method="WAVE",
            payment_status=Order.PaymentStatusChoices.PAID,
            status=Order.StatusChoices.CONFIRMED,
            promo_code="ONCE10",
            discount_fcfa=6500,
            subtotal_fcfa=65000,
            shipping_fee_fcfa=2000,
            total_fcfa=60500,
        )

        # 1. Validation refusée pour le même client connecté
        v1 = self.client.post(
            "/api/v1/promos/validate",
            data=json.dumps({"code": "ONCE10", "subtotal_fcfa": 65000, "shipping_fee_fcfa": 2000}),
            content_type="application/json",
            **self.customer_headers,
        )
        self.assertEqual(v1.status_code, 200)
        self.assertFalse(v1.json()["valid"])

        # 2. Validation refusée même en invité avec le même e-mail
        v2 = self.client.post(
            "/api/v1/promos/validate",
            data=json.dumps({
                "code": "ONCE10",
                "subtotal_fcfa": 65000,
                "shipping_fee_fcfa": 2000,
                "email": self.customer.email,
            }),
            content_type="application/json",
        )
        self.assertEqual(v2.status_code, 200)
        self.assertFalse(v2.json()["valid"])

        # 3. Un autre client avec un autre e-mail peut toujours l'utiliser
        v3 = self.client.post(
            "/api/v1/promos/validate",
            data=json.dumps({
                "code": "ONCE10",
                "subtotal_fcfa": 65000,
                "shipping_fee_fcfa": 2000,
                "email": "nouveau.client@etsle.ci",
            }),
            content_type="application/json",
        )
        self.assertEqual(v3.status_code, 200)
        self.assertTrue(v3.json()["valid"])

    def test_exclusive_assigned_promo_codes_and_my_coupons_endpoint(self):
        import json
        from accounts.models import Notification

        other_customer = User.objects.create_user(
            email="autre-client@etsle.ci",
            password="StrongPassword123!",
            first_name="Koffi",
            last_name="Yao",
        )
        other_headers = {"HTTP_AUTHORIZATION": f"Bearer {create_token(other_customer.id)}"}

        # 1. Admin crée un code privilège exclusif relié uniquement à self.customer
        create_res = self.client.post(
            "/api/v1/v-ctrl-x9k/promos",
            data=json.dumps({
                "code": "VIP-AYA-20",
                "description": "Remise fidélité personnelle -20%",
                "discount_type": "PERCENT",
                "discount_value": 20,
                "min_order_fcfa": 0,
                "max_uses": 1,
                "max_uses_per_customer": 1,
                "is_active": True,
                "assigned_user_ids": [str(self.customer.uid)],
            }),
            content_type="application/json",
            **self.admin_headers,
        )
        self.assertEqual(create_res.status_code, 201)
        body = create_res.json()
        self.assertTrue(body["is_exclusive"])
        self.assertEqual(len(body["assigned_users"]), 1)
        self.assertEqual(body["assigned_users"][0]["email"], self.customer.email)

        # Notification client générée automatiquement
        self.assertTrue(
            Notification.objects.filter(
                recipient_id=self.customer.id, title__icontains="VIP-AYA-20"
            ).exists()
        )

        # 2. self.customer voit VIP-AYA-20 dans GET /api/v1/my-coupons et peut le valider
        my_coupons = self.client.get("/api/v1/my-coupons", **self.customer_headers)
        self.assertEqual(my_coupons.status_code, 200)
        codes = [c["code"] for c in my_coupons.json()]
        self.assertIn("VIP-AYA-20", codes)

        ok_val = self.client.post(
            "/api/v1/promos/validate",
            data=json.dumps({"code": "VIP-AYA-20", "subtotal_fcfa": 65000, "shipping_fee_fcfa": 2000}),
            content_type="application/json",
            **self.customer_headers,
        )
        self.assertEqual(ok_val.status_code, 200)
        self.assertTrue(ok_val.json()["valid"])

        # 3. Sécurité : un autre client NE voit PAS le coupon et NE peut PAS l'utiliser
        other_coupons = self.client.get("/api/v1/my-coupons", **other_headers)
        self.assertEqual(other_coupons.status_code, 200)
        self.assertNotIn("VIP-AYA-20", [c["code"] for c in other_coupons.json()])

        bad_val_other = self.client.post(
            "/api/v1/promos/validate",
            data=json.dumps({"code": "VIP-AYA-20", "subtotal_fcfa": 65000, "shipping_fee_fcfa": 2000}),
            content_type="application/json",
            **other_headers,
        )
        self.assertEqual(bad_val_other.status_code, 200)
        self.assertFalse(bad_val_other.json()["valid"])

        # 4. Sécurité : un invité non connecté NE peut PAS l'utiliser non plus
        bad_val_guest = self.client.post(
            "/api/v1/promos/validate",
            data=json.dumps({"code": "VIP-AYA-20", "subtotal_fcfa": 65000, "shipping_fee_fcfa": 2000}),
            content_type="application/json",
        )
        self.assertEqual(bad_val_guest.status_code, 200)
        self.assertFalse(bad_val_guest.json()["valid"])
