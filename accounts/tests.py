from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from accounts.auth_helpers import create_token
from accounts.models import StaffRole

User = get_user_model()


class AccountsAuthAndRbacTestCase(TestCase):
    def setUp(self):
        self.client = Client()
        self.customer = User.objects.create_user(
            email="client-rbac@etsle.ci",
            password="StrongPassword123!",
            first_name="Koffi",
            last_name="Yao",
        )
        self.role_orders = StaffRole.objects.create(
            code="ORDERS_AGENT",
            name="Agent Commandes",
            permissions=["orders.view", "orders.manage"],
        )
        self.staff_orders = User.objects.create_user(
            email="orders-staff@etsle.ci",
            password="StrongPassword123!",
            is_staff=True,
            account_type="COLLABORATOR",
            role=self.role_orders,
        )

    def test_rbac_permissions_enforced(self):
        self.assertFalse(self.customer.has_estle_perm("products.manage"))
        self.assertTrue(self.staff_orders.has_estle_perm("orders.view"))
        self.assertTrue(self.staff_orders.has_estle_perm("orders.manage"))
        self.assertFalse(self.staff_orders.has_estle_perm("products.manage"))

        staff_headers = {
            "HTTP_AUTHORIZATION": f"Bearer {create_token(self.staff_orders.id)}"
        }
        # Allowed on orders
        ok_orders = self.client.get("/api/v1/v-ctrl-x9k/orders", **staff_headers)
        self.assertEqual(ok_orders.status_code, 200)

        # Denied on products (missing products.manage)
        denied_products = self.client.get("/api/v1/v-ctrl-x9k/products", **staff_headers)
        self.assertEqual(denied_products.status_code, 403)

    def test_unauthenticated_me_rejected(self):
        resp = self.client.get("/api/v1/auth/me")
        self.assertEqual(resp.status_code, 401)

    def test_jwt_sec_fp_instant_revocation_on_password_change(self):
        token = create_token(self.customer.id, token_type="access", user=self.customer)
        headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"}

        ok = self.client.get("/api/v1/auth/me", **headers)
        self.assertEqual(ok.status_code, 200)

        # Changement de mot de passe -> révocation instantanée du JWT existant
        self.customer.set_password("NewStrongerPassword999!")
        self.customer.save()

        revoked = self.client.get("/api/v1/auth/me", **headers)
        self.assertEqual(revoked.status_code, 401)

    def test_waf_anti_hpp_and_bot_probe_blocked(self):
        # Sonde bot /admin -> 404 immédiat + X-Robots-Tag
        probe = self.client.get("/admin/login")
        self.assertEqual(probe.status_code, 404)
        self.assertIn("noindex", probe.get("X-Robots-Tag", ""))

        # Anti-HPP : paramètre scalaire dupliqué -> 400
        hpp = self.client.get("/api/v1/products?limit=10&limit=999")
        self.assertEqual(hpp.status_code, 400)

        # En-têtes de sécurité API
        ok = self.client.get("/api/v1/products")
        self.assertEqual(ok.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(ok.get("X-Frame-Options"), "DENY")
        self.assertEqual(ok.get("X-Permitted-Cross-Domain-Policies"), "none")

    def test_totp_encryption_at_rest(self):
        from core.crypto import decrypt_secret, encrypt_secret

        raw = "JBSWY3DPEHPK3PXP"
        encrypted = encrypt_secret(raw)
        self.assertNotEqual(encrypted, raw)
        self.assertTrue(encrypted.startswith(("enc:f1:", "enc:h1:")))
        self.assertEqual(decrypt_secret(encrypted), raw)

    def test_refresh_token_rotation_and_replay_detection(self):
        import json

        login_resp = self.client.post(
            "/api/v1/auth/login",
            data=json.dumps({"email": self.customer.email, "password": "StrongPassword123!"}),
            content_type="application/json",
        )
        self.assertEqual(login_resp.status_code, 200)
        # Vérifier présence des cookies HttpOnly + CSRF
        self.assertIn("etsle_access_token", login_resp.cookies)
        self.assertIn("etsle_csrf_token", login_resp.cookies)

        first_refresh = login_resp.json()["refresh_token"]

        # 1ère rotation -> OK
        rot1 = self.client.post(
            "/api/v1/auth/refresh",
            data=json.dumps({"refresh_token": first_refresh}),
            content_type="application/json",
        )
        self.assertEqual(rot1.status_code, 200)
        second_refresh = rot1.json()["refresh_token"]
        self.assertNotEqual(first_refresh, second_refresh)

        # Rejeu du 1er refresh token -> vol détecté -> 401 + révocation de la famille entière
        replay = self.client.post(
            "/api/v1/auth/refresh",
            data=json.dumps({"refresh_token": first_refresh}),
            content_type="application/json",
        )
        self.assertEqual(replay.status_code, 401)

        # Même le 2e refresh token de la même famille est désormais révoqué !
        after_theft = self.client.post(
            "/api/v1/auth/refresh",
            data=json.dumps({"refresh_token": second_refresh}),
            content_type="application/json",
        )
        self.assertEqual(after_theft.status_code, 401)

    def test_rgpd_export_and_account_anonymization(self):
        import json

        tok = create_token(self.customer.id, token_type="access", user=self.customer)
        headers = {"HTTP_AUTHORIZATION": f"Bearer {tok}"}

        exp = self.client.get("/api/v1/auth/me/export", **headers)
        self.assertEqual(exp.status_code, 200)
        data = json.loads(exp.content.decode("utf-8"))
        self.assertEqual(data["profile"]["email"], self.customer.email)

        anon = self.client.post(
            "/api/v1/auth/me/anonymize",
            data=json.dumps({"password": "StrongPassword123!", "confirm": "SUPPRIMER"}),
            content_type="application/json",
            **headers,
        )
        self.assertEqual(anon.status_code, 200)
        self.customer.refresh_from_db()
        self.assertFalse(self.customer.is_active)
        self.assertTrue(self.customer.email.endswith("@anonymized.etsle"))
