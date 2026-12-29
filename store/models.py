import os
import uuid
from django.conf import settings
from django.db import models


def build_media_public_url(chemin_relatif: str) -> str:
    """
    Reconstruit dynamiquement l'URL publique d'un média à partir de son chemin relatif
    et de R2_PUBLIC_URL. Ne stocke jamais le domaine en base de données.
    """
    rel = (chemin_relatif or "").strip().lstrip("/")
    if not rel:
        return ""
    if rel.startswith(("http://", "https://")):
        return rel
    r2_public = getattr(settings, "R2_PUBLIC_URL", "").strip().rstrip("/")
    if r2_public:
        return f"{r2_public}/{rel}"
    backend_base = os.getenv("BACKEND_PUBLIC_URL", "http://127.0.0.1:8000").strip().rstrip("/")
    return f"{backend_base}/media/{rel}"


class Collection(models.Model):
    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    class ThemePresetChoices(models.TextChoices):
        LIGHT = "LIGHT", "Clair Éditorial (Défaut)"
        STREETWEAR = "STREETWEAR", "Streetwear Contraste"
        GOTHIC = "GOTHIC", "Gothique Obsidienne"

    code = models.CharField(max_length=50, default="01 — STREETWEAR")
    name = models.CharField(max_length=150)
    slug = models.SlugField(max_length=180, unique=True, db_index=True)
    subtitle = models.CharField(max_length=255, blank=True)
    description = models.TextField()
    editorial_quote = models.CharField(max_length=255, blank=True)
    hero_image = models.URLField(max_length=500)
    secondary_image = models.URLField(max_length=500, blank=True)
    theme_preset = models.CharField(
        max_length=20,
        choices=ThemePresetChoices.choices,
        default=ThemePresetChoices.LIGHT,
        db_index=True,
    )
    accent_color = models.CharField(max_length=20, default="#0E2920")
    showcase_index = models.PositiveSmallIntegerField(default=1, db_index=True)
    shader_type = models.CharField(max_length=40, default="cloth")
    hero_model_url = models.CharField(
        max_length=500,
        default="/models/estle-samurai.glb",
        blank=True,
    )
    show_in_hero = models.BooleanField(default=True, db_index=True)
    is_featured = models.BooleanField(default=True)
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Collection"
        verbose_name_plural = "Collections"
        ordering = ["showcase_index", "name"]

    def __str__(self):
        return f"{self.code} : {self.name}"


class ProductSubCategory(models.Model):
    """
    Sous-catégorie administrable par univers produit :
    - CLOTHING (Vêtements : Hoodies, T-Shirts, Vestes, Pantalons...)
    - FOOTWEAR (Chaussures : Boots, Sneakers, High-Tops, Plateformes...)
    - ACCESSORIES (Accessoires : Sacs, Bijoux, Casquettes, Ceintures...)
    """

    class UniverseChoices(models.TextChoices):
        CLOTHING = "CLOTHING", "Vêtements"
        FOOTWEAR = "FOOTWEAR", "Footwear"
        ACCESSORIES = "ACCESSORIES", "Accessoires"

    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    universe = models.CharField(
        max_length=20,
        choices=UniverseChoices.choices,
        default=UniverseChoices.CLOTHING,
        db_index=True,
    )
    name = models.CharField(max_length=120, db_index=True)
    slug = models.SlugField(max_length=140, db_index=True)
    display_order = models.PositiveSmallIntegerField(default=0, db_index=True)
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Sous-catégorie Produit"
        verbose_name_plural = "Sous-catégories Produits"
        ordering = ["universe", "display_order", "name"]
        unique_together = ("universe", "slug")

    def __str__(self):
        return f"[{self.universe}] {self.name}"


class Product(models.Model):
    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    class CategoryChoices(models.TextChoices):
        STREETWEAR = "STREETWEAR", "STREETWEAR"
        GOTHIQUE = "GOTHIQUE", "GOTHIQUE"
        FOOTWEAR = "FOOTWEAR", "FOOTWEAR"
        ACCESSORIES = "ACCESSORIES", "ACCESSORIES"

    collection = models.ForeignKey(
        Collection,
        related_name="products",
        on_delete=models.CASCADE,
        db_index=True,
    )
    category = models.CharField(
        max_length=80,
        default=CategoryChoices.STREETWEAR,
        db_index=True,
    )
    subcategory = models.ForeignKey(
        ProductSubCategory,
        related_name="products",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        db_index=True,
    )
    name = models.CharField(max_length=200, db_index=True)
    slug = models.SlugField(max_length=220, unique=True, db_index=True)
    sku = models.CharField(max_length=64, unique=True, db_index=True)
    price_fcfa = models.PositiveIntegerField(db_index=True)
    compare_at_price_fcfa = models.PositiveIntegerField(null=True, blank=True)
    short_description = models.CharField(max_length=255, blank=True)
    description = models.TextField()
    fabric_specs = models.CharField(
        max_length=255,
        default="Coton lourd 520 GSM • Teinture obsidienne • Finition main Abidjan",
    )
    cut_specs = models.CharField(
        max_length=255,
        default="Coupe Architecturale Oversize • Épaules structurées",
    )
    care_instructions = models.CharField(
        max_length=255,
        default="Lavage à froid 30°C à l'envers • Séchage à plat à l'ombre",
    )
    shader_preset = models.CharField(max_length=30, default="cloth")
    is_new_arrival = models.BooleanField(default=False, db_index=True)
    is_featured = models.BooleanField(default=True, db_index=True)
    is_out_of_stock_override = models.BooleanField(default=False, db_index=True)
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Pièce ETSLE"
        verbose_name_plural = "Pièces ETSLE"
        ordering = ["-is_featured", "-created_at"]

    def __str__(self):
        return f"{self.name} ({self.price_fcfa} FCFA)"


class MediaFolder(models.Model):
    """Dossier virtuel de classement pour la médiathèque Cloudflare R2."""

    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    nom = models.CharField(max_length=150, unique=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "media_folders"
        verbose_name = "Dossier Médiathèque"
        verbose_name_plural = "Dossiers Médiathèque"
        ordering = ["nom"]

    def __str__(self):
        return self.nom


class Media(models.Model):
    """
    Table locale 'medias' indexant les fichiers hébergés sur Cloudflare R2.
    Stocke uniquement 'chemin_relatif' (jamais l'URL complète) afin de permettre
    un changement transparent de R2_PUBLIC_URL en production.
    """

    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    nom_original = models.CharField(max_length=255)
    chemin_relatif = models.CharField(max_length=500, unique=True, db_index=True)
    dossier = models.CharField(max_length=150, default="general", db_index=True)
    taille_octets = models.PositiveBigIntegerField(default=0)
    type_mime = models.CharField(max_length=100, default="image/webp")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "medias"
        verbose_name = "Média R2"
        verbose_name_plural = "Médiathèque R2"
        ordering = ["-created_at", "-id"]

    @property
    def public_url(self) -> str:
        return build_media_public_url(self.chemin_relatif)

    def __str__(self):
        return f"[{self.dossier}] {self.nom_original} ({self.chemin_relatif})"


class ProductImage(models.Model):
    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    class ViewTypeChoices(models.TextChoices):
        FRONT = "FRONT", "Vue de Face"
        BACK = "BACK", "Vue de Dos"
        DETAIL = "DETAIL", "Gros Plan Coutures & Matière"
        LOOKBOOK = "LOOKBOOK", "Silhouette Éditoriale"

    product = models.ForeignKey(Product, related_name="images", on_delete=models.CASCADE)
    media = models.ForeignKey(
        Media,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="product_images",
        db_index=True,
    )
    image_url = models.CharField(max_length=500, blank=True, default="")
    view_type = models.CharField(
        max_length=20, choices=ViewTypeChoices.choices, default=ViewTypeChoices.FRONT
    )
    caption = models.CharField(max_length=200, blank=True)
    display_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["display_order", "id"]

    @property
    def resolved_url(self) -> str:
        if self.media_id and self.media:
            return self.media.public_url
        raw = (self.image_url or "").strip()
        if not raw:
            return ""
        if raw.startswith(("http://", "https://", "/")):
            return raw
        return build_media_public_url(raw)

    def __str__(self):
        return f"{self.product.name} [{self.view_type}]"


class ProductVariant(models.Model):
    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    product = models.ForeignKey(Product, related_name="variants", on_delete=models.CASCADE)
    size = models.CharField(max_length=15, db_index=True)  # S, M, L, XL, XXL, OS
    color_name = models.CharField(max_length=60, default="Obsidian Black", db_index=True)
    color_hex = models.CharField(max_length=15, default="#080808")
    stock = models.PositiveIntegerField(default=10)
    sku_variant = models.CharField(max_length=80, unique=True)

    class Meta:
        unique_together = ("product", "size", "color_name")
        ordering = ["id"]

    def __str__(self):
        return f"{self.product.name} — {self.size} / {self.color_name} (Stock: {self.stock})"


class PaymentMethodConfig(models.Model):
    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    code = models.CharField(max_length=30, unique=True)  # WAVE, ORANGE_MONEY, MTN_MOMO, CARD
    name = models.CharField(max_length=100)
    description = models.CharField(max_length=255)
    instructions = models.TextField(blank=True)
    badge_label = models.CharField(max_length=80, default="Instantané")
    is_active = models.BooleanField(default=True)
    display_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["display_order", "id"]

    def __str__(self):
        status = "ACTIF" if self.is_active else "BIENTÔT DISPONIBLE"
        return f"{self.name} ({status})"


class SiteContent(models.Model):
    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    key = models.CharField(max_length=80, unique=True, db_index=True)
    section = models.CharField(max_length=40, default="GENERAL", db_index=True)
    title = models.CharField(max_length=255)
    subtitle = models.CharField(max_length=255, blank=True)
    body = models.TextField()
    cta_label = models.CharField(max_length=100, blank=True)
    display_order = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["section", "display_order", "key"]

    def __str__(self):
        return f"CMS [{self.key}] — {self.title}"


class Order(models.Model):
    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    class StatusChoices(models.TextChoices):
        PENDING = "PENDING", "En attente"
        CONFIRMED = "CONFIRMED", "Confirmée"
        SHIPPING = "SHIPPING", "En livraison"
        DELIVERED = "DELIVERED", "Livrée"
        CANCELLED = "CANCELLED", "Annulée"

    class PaymentStatusChoices(models.TextChoices):
        PENDING = "PENDING", "En attente"
        PAID = "PAID", "Confirmé"
        FAILED = "FAILED", "Échoué"

    order_number = models.CharField(max_length=64, unique=True, db_index=True, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="orders",
    )
    email = models.EmailField(db_index=True)
    full_name = models.CharField(max_length=150)
    phone = models.CharField(max_length=40)
    delivery_zone_type = models.CharField(max_length=20, default="ABIDJAN")  # ABIDJAN / INTERIEUR
    city = models.CharField(max_length=100, default="Abidjan")
    commune = models.CharField(max_length=100, default="Cocody")
    address_details = models.CharField(max_length=255)
    landmark = models.CharField(max_length=255, blank=True)
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    payment_method = models.CharField(max_length=30, default="WAVE")
    payment_reference = models.CharField(max_length=120, blank=True)
    payment_gateway_ref = models.CharField(max_length=160, blank=True, db_index=True)
    payment_checkout_url = models.URLField(max_length=600, blank=True)
    payment_status = models.CharField(
        max_length=20,
        choices=PaymentStatusChoices.choices,
        default=PaymentStatusChoices.PAID,
        db_index=True,
    )
    status = models.CharField(
        max_length=20,
        choices=StatusChoices.choices,
        default=StatusChoices.CONFIRMED,
        db_index=True,
    )
    promo_code = models.CharField(max_length=40, blank=True, db_index=True)
    discount_fcfa = models.PositiveIntegerField(default=0)
    subtotal_fcfa = models.PositiveIntegerField(default=0)
    shipping_fee_fcfa = models.PositiveIntegerField(default=2000)
    total_fcfa = models.PositiveIntegerField(default=0)
    carrier_name = models.CharField(max_length=120, blank=True, default="")
    tracking_number = models.CharField(max_length=120, blank=True, default="")
    tracking_url = models.CharField(max_length=500, blank=True, default="")
    idempotency_key = models.CharField(max_length=120, unique=True, null=True, blank=True, db_index=True)
    cgv_accepted_at = models.DateTimeField(null=True, blank=True)
    cgv_accepted_ip = models.CharField(max_length=64, blank=True, default="")
    cgv_version = models.CharField(max_length=32, blank=True, default="2026.1")
    notes = models.TextField(blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Commande ETSLE"
        verbose_name_plural = "Commandes ETSLE"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status", "payment_status", "created_at"], name="order_status_pay_created_idx"),
        ]

    def save(self, *args, **kwargs):
        if not self.order_number:
            self.order_number = f"ETSLE-CI-{uuid.uuid4().hex[:8].upper()}"
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.order_number} — {self.full_name} ({self.total_fcfa} FCFA)"


class OrderItem(models.Model):
    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    order = models.ForeignKey(Order, related_name="items", on_delete=models.CASCADE)
    product = models.ForeignKey(Product, null=True, on_delete=models.SET_NULL)
    variant = models.ForeignKey(ProductVariant, null=True, on_delete=models.SET_NULL)
    product_name = models.CharField(max_length=200)
    product_slug = models.CharField(max_length=220, blank=True)
    image_url = models.URLField(max_length=500, blank=True)
    size = models.CharField(max_length=15)
    color_name = models.CharField(max_length=60)
    unit_price_fcfa = models.PositiveIntegerField()
    quantity = models.PositiveIntegerField(default=1)
    subtotal_fcfa = models.PositiveIntegerField()

    def __str__(self):
        return f"{self.quantity}x {self.product_name} ({self.size} / {self.color_name})"


class Look(models.Model):
    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    collection = models.ForeignKey(
        Collection,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="looks",
        db_index=True,
    )
    code = models.CharField(max_length=50, default="LOOK 01", db_index=True)
    title = models.CharField(max_length=200)
    season = models.CharField(max_length=150, default="AW26 • ABIDJAN STUDIO")
    silhouette_image = models.URLField(max_length=600)
    back_silhouette_image = models.CharField(max_length=600, blank=True, default="")
    styling_notes = models.TextField(blank=True)
    coordinates = models.CharField(max_length=150, default="5.3599° N • 4.0083° W")
    display_order = models.PositiveIntegerField(default=0, db_index=True)
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Look Éditorial"
        verbose_name_plural = "Looks Éditoriaux"
        ordering = ["display_order", "id"]

    def __str__(self):
        return f"{self.code} — {self.title}"


class LookPiece(models.Model):
    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    class RoleChoices(models.TextChoices):
        TOP = "TOP", "HAUT"
        OUTERWEAR = "OUTERWEAR", "OUTERWEAR / VESTE"
        BOTTOM = "BOTTOM", "BAS"
        FOOTWEAR_ACC = "FOOTWEAR / ACC", "CHAUSSURES / ACCESSOIRE"
        SAC = "SAC", "SAC / MAROQUINERIE"
        ACCESSOIRE = "ACCESSOIRE", "ACCESSOIRE"
        BIJOU_COIFFE = "BIJOU / COIFFE", "BIJOU / COIFFE"

    look = models.ForeignKey(Look, related_name="pieces", on_delete=models.CASCADE)
    role = models.CharField(
        max_length=40,
        default=RoleChoices.TOP,
    )
    product = models.ForeignKey(
        Product,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="look_appearances",
    )
    fallback_name = models.CharField(max_length=200, blank=True)
    fallback_price_fcfa = models.PositiveIntegerField(default=0)
    fallback_image = models.URLField(max_length=600, blank=True)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = "Pièce de Look"
        verbose_name_plural = "Pièces de Look"
        ordering = ["order", "id"]

    def __str__(self):
        name = self.product.name if self.product else self.fallback_name
        return f"[{self.role}] {name} ({self.look.code})"


class ProductReview(models.Model):
    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    class StatusChoices(models.TextChoices):
        PENDING = "PENDING", "En attente de validation"
        APPROVED = "APPROVED", "Validé & Publié"
        REJECTED = "REJECTED", "Refusé"

    product = models.ForeignKey(
        Product,
        related_name="reviews",
        on_delete=models.CASCADE,
        db_index=True,
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="product_reviews",
        on_delete=models.CASCADE,
        db_index=True,
    )
    order = models.ForeignKey(
        Order,
        related_name="reviews",
        on_delete=models.CASCADE,
    )
    order_item = models.OneToOneField(
        OrderItem,
        related_name="review",
        on_delete=models.CASCADE,
    )
    rating = models.PositiveSmallIntegerField()  # 1 à 5 étoiles
    title = models.CharField(max_length=140, blank=True)
    comment = models.TextField()
    status = models.CharField(
        max_length=20,
        choices=StatusChoices.choices,
        default=StatusChoices.PENDING,
        db_index=True,
    )
    moderated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="moderated_reviews",
    )
    moderation_note = models.CharField(max_length=255, blank=True)
    moderated_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Avis Client"
        verbose_name_plural = "Avis Clients"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.product.name} — {self.rating}★ ({self.status})"


class PromoCode(models.Model):
    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    class DiscountTypeChoices(models.TextChoices):
        PERCENT = "PERCENT", "Pourcentage (%)"
        FIXED = "FIXED", "Montant fixe (FCFA)"
        FREE_SHIPPING = "FREE_SHIPPING", "Livraison offerte"

    code = models.CharField(max_length=40, unique=True, db_index=True)
    description = models.CharField(max_length=255, blank=True)
    discount_type = models.CharField(
        max_length=20,
        choices=DiscountTypeChoices.choices,
        default=DiscountTypeChoices.PERCENT,
    )
    discount_value = models.PositiveIntegerField(default=10)
    min_order_fcfa = models.PositiveIntegerField(default=0)
    max_uses = models.PositiveIntegerField(default=0)  # 0 = illimité globalement
    max_uses_per_customer = models.PositiveIntegerField(
        default=0,
        help_text="Nombre max d'utilisations par client (0 = illimité, 1 = usage unique par client).",
    )
    uses_count = models.PositiveIntegerField(default=0)
    expires_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True, db_index=True)
    assigned_users = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name="assigned_promo_codes",
        help_text="Si renseigné, ce code promo est strictement réservé aux clients sélectionnés.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Code Promo"
        verbose_name_plural = "Codes Promo"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.code} ({self.discount_type}: {self.discount_value})"


class WishlistItem(models.Model):
    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="wishlist_items",
        on_delete=models.CASCADE,
        db_index=True,
    )
    product = models.ForeignKey(
        Product,
        related_name="wishlisted_by",
        on_delete=models.CASCADE,
        db_index=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("user", "product")
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.user} ♥ {self.product.name}"


class ReturnRequest(models.Model):
    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)

    class TypeChoices(models.TextChoices):
        EXCHANGE = "EXCHANGE", "Échange de taille / pièce"
        COUPON = "COUPON", "Retour contre Coupon Avoir"
        REFUND = "REFUND", "Retour & Remboursement"

    class StatusChoices(models.TextChoices):
        PENDING = "PENDING", "En attente"
        APPROVED = "APPROVED", "Approuvée"
        REJECTED = "REJECTED", "Refusée"
        COMPLETED = "COMPLETED", "Terminée"

    class CashoutStatusChoices(models.TextChoices):
        NONE = "NONE", "Aucune demande"
        REQUESTED = "REQUESTED", "Demande de retrait en attente"
        APPROVED = "APPROVED", "Retrait validé (en cours de transfert)"
        TRANSFERRED = "TRANSFERRED", "Montant transféré"
        REJECTED = "REJECTED", "Demande refusée (coupon réactivé)"

    order = models.ForeignKey(
        Order,
        related_name="return_requests",
        on_delete=models.CASCADE,
        db_index=True,
    )
    order_item = models.ForeignKey(
        OrderItem,
        null=True,
        blank=True,
        related_name="return_requests",
        on_delete=models.SET_NULL,
    )
    quantity = models.PositiveIntegerField(default=1)
    item_label = models.CharField(max_length=220, blank=True)
    refund_amount_fcfa = models.PositiveIntegerField(default=0)
    issued_coupon_code = models.CharField(max_length=40, blank=True, db_index=True)
    coupon_issued_at = models.DateTimeField(null=True, blank=True)
    item_received_in_premises = models.BooleanField(default=False, db_index=True)
    item_received_at = models.DateTimeField(null=True, blank=True)
    item_received_by = models.CharField(max_length=150, blank=True, default="")
    cashout_status = models.CharField(
        max_length=20,
        choices=CashoutStatusChoices.choices,
        default=CashoutStatusChoices.NONE,
        db_index=True,
    )
    cashout_method = models.CharField(max_length=40, blank=True, default="")
    cashout_account_name = models.CharField(max_length=150, blank=True, default="")
    cashout_account_details = models.CharField(max_length=200, blank=True, default="")
    cashout_requested_at = models.DateTimeField(null=True, blank=True)
    cashout_processed_at = models.DateTimeField(null=True, blank=True)
    cashout_transfer_reference = models.CharField(max_length=120, blank=True, default="")
    cashout_admin_note = models.CharField(max_length=255, blank=True, default="")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        related_name="return_requests",
        on_delete=models.SET_NULL,
    )
    request_type = models.CharField(
        max_length=20,
        choices=TypeChoices.choices,
        default=TypeChoices.EXCHANGE,
    )
    reason = models.CharField(max_length=200)
    desired_size = models.CharField(max_length=20, blank=True)
    details = models.TextField(blank=True)
    status = models.CharField(
        max_length=20,
        choices=StatusChoices.choices,
        default=StatusChoices.PENDING,
        db_index=True,
    )
    admin_note = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Demande de Retour / Échange"
        verbose_name_plural = "Demandes de Retour / Échange"
        ordering = ["-created_at"]

    def __str__(self):
        return f"RMA #{self.id} — {self.order.order_number} ({self.status})"


class StockAlert(models.Model):
    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    product = models.ForeignKey(
        Product,
        related_name="stock_alerts",
        on_delete=models.CASCADE,
        db_index=True,
    )
    size = models.CharField(max_length=20, blank=True)
    email = models.EmailField(db_index=True)
    phone = models.CharField(max_length=40, blank=True)
    notified = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Alerte {self.email} → {self.product.name} ({self.size or 'ALL'})"


class NewsletterSubscriber(models.Model):
    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    email = models.EmailField(unique=True, db_index=True)
    source = models.CharField(max_length=60, default="footer")
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.email


class SiteAnnouncement(models.Model):
    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    class StyleChoices(models.TextChoices):
        MARQUEE = "MARQUEE", "Ruban défilant (Marquee)"
        BANNER = "BANNER", "Bandeau fixe (Banner)"
        POPUP = "POPUP", "Fenêtre Promo (Pop-up)"

    class ThemeChoices(models.TextChoices):
        OBSIDIAN = "OBSIDIAN", "Noir Obsidienne & Or"
        PINE = "PINE", "Vert Sapin & Or"
        GOLD = "GOLD", "Or Antique & Noir"
        CRIMSON = "CRIMSON", "Carmin Couture & Ivoire"

    class PlacementChoices(models.TextChoices):
        GLOBAL = "GLOBAL", "Tout le site"
        HOME = "HOME", "Page d'accueil uniquement"
        SHOP = "SHOP", "Boutique & Collections"

    title = models.CharField(max_length=80, default="ANNONCE")
    message = models.CharField(max_length=320)
    link_url = models.CharField(max_length=255, blank=True)
    link_label = models.CharField(max_length=80, blank=True)
    display_style = models.CharField(
        max_length=20,
        choices=StyleChoices.choices,
        default=StyleChoices.MARQUEE,
        db_index=True,
    )
    theme_color = models.CharField(
        max_length=20,
        choices=ThemeChoices.choices,
        default=ThemeChoices.OBSIDIAN,
    )
    placement = models.CharField(
        max_length=20,
        choices=PlacementChoices.choices,
        default=PlacementChoices.GLOBAL,
    )
    display_order = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Annonce / Ruban Promo"
        verbose_name_plural = "Annonces & Rubans Promo"
        ordering = ["display_order", "-created_at"]

    def __str__(self):
        return f"[{self.display_style}] {self.title}: {self.message[:40]}"


class FaqItem(models.Model):
    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    question = models.CharField(max_length=260)
    answer = models.TextField()
    category = models.CharField(max_length=40, default="GÉNÉRAL")
    display_order = models.PositiveSmallIntegerField(default=0, db_index=True)
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Question FAQ"
        verbose_name_plural = "Questions FAQ"
        ordering = ["display_order", "id"]

    def __str__(self):
        return f"[{self.category}] {self.question[:60]}"


class BrandNewsPost(models.Model):
    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)

    class CategoryChoices(models.TextChoices):
        ARRIVAGE = "ARRIVAGE", "Nouvel Arrivage / Drop"
        EVENEMENT = "EVENEMENT", "Show & Défilé"
        BOUTIQUE = "BOUTIQUE", "Showroom & Boutique"
        ANNONCE = "ANNONCE", "Annonce Maison"
        COLLAB = "COLLAB", "Collaboration & Presse"

    category = models.CharField(
        max_length=20,
        choices=CategoryChoices.choices,
        default=CategoryChoices.ANNONCE,
        db_index=True,
    )
    title = models.CharField(max_length=180)
    excerpt = models.CharField(max_length=320)
    body = models.TextField(blank=True)
    image_url = models.CharField(max_length=600, blank=True)
    event_date = models.CharField(max_length=80, blank=True)
    location = models.CharField(max_length=120, blank=True)
    cta_label = models.CharField(max_length=80, blank=True)
    cta_url = models.CharField(max_length=255, blank=True)
    is_featured = models.BooleanField(default=False, db_index=True)
    display_order = models.PositiveSmallIntegerField(default=0, db_index=True)
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Actualité / Événement Maison"
        verbose_name_plural = "Actualités & Événements Maison"
        ordering = ["-is_featured", "display_order", "-created_at"]

    def __str__(self):
        return f"[{self.category}] {self.title[:50]}"


class CompanySettings(models.Model):
    """Coordonnées globales de la Maison ETSLE pilotées depuis le CMS Studio."""

    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    company_name = models.CharField(max_length=120, default="ETSLE")
    contact_email = models.EmailField(
        max_length=180,
        default="conciergerie@estle.ci",
        help_text="E-mail public affiché sur le site (Contact, Factures, Mentions légales).",
    )
    form_recipient_email = models.CharField(
        max_length=400,
        default="estlecotedivoire@gmail.com",
        help_text="E-mail(s) de réception des formulaires (Contact, alertes commandes/retours). Séparer par virgule si plusieurs.",
    )
    phone_display = models.CharField(
        max_length=60,
        default="+225 07 00 00 00 00",
        help_text="Numéro de téléphone affiché sur le site.",
    )
    whatsapp_number = models.CharField(
        max_length=30,
        default="2250700000000",
        help_text="Numéro WhatsApp international sans '+' ni espaces (utilisé par le bouton flottant WhatsApp).",
    )
    whatsapp_message = models.CharField(
        max_length=320,
        default="Bonjour la Conciergerie ETSLE, je souhaite obtenir un renseignement.",
        help_text="Message pré-rempli lors du clic sur le bouton flottant WhatsApp.",
    )
    address = models.CharField(
        max_length=255,
        default="Cocody — Riviera / Zone 4, Abidjan, Côte d'Ivoire",
        help_text="Adresse complète du Showroom (page Contact).",
    )
    short_address = models.CharField(
        max_length=200,
        default="Cocody Riviera, Abidjan, Côte d'Ivoire",
        help_text="Adresse courte (Footer, Factures PDF, Mentions légales).",
    )
    gps_coordinates = models.CharField(
        max_length=80,
        default="5.3599° N, 4.0083° W",
    )
    opening_hours = models.CharField(
        max_length=160,
        default="Lun – Sam : 10h00 – 19h30 GMT",
    )
    instagram_handle = models.CharField(max_length=80, default="@etsle.official", blank=True)
    instagram_url = models.CharField(max_length=300, default="", blank=True)
    tiktok_handle = models.CharField(max_length=80, default="@etsle.official", blank=True)
    tiktok_url = models.CharField(max_length=300, default="", blank=True)
    facebook_url = models.CharField(max_length=300, default="", blank=True)
    x_url = models.CharField(max_length=300, default="", blank=True)
    youtube_url = models.CharField(max_length=300, default="", blank=True)
    snapchat_url = models.CharField(max_length=300, default="", blank=True)
    linkedin_url = models.CharField(max_length=300, default="", blank=True)
    shipping_free_threshold_fcfa = models.PositiveIntegerField(
        default=180000,
        help_text="Seuil (en FCFA) à partir duquel la livraison Abidjan est offerte (0 = désactivé).",
    )
    shipping_abidjan_center_fcfa = models.PositiveIntegerField(
        default=2000,
        help_text="Tarif livraison Abidjan Centre (Cocody, Plateau, Marcory, Zone 4, Treichville, Koumassi, Port-Bouët).",
    )
    shipping_abidjan_periphery_fcfa = models.PositiveIntegerField(
        default=3000,
        help_text="Tarif livraison Abidjan Périphérie (communes listées ci-dessous).",
    )
    shipping_interior_fcfa = models.PositiveIntegerField(
        default=5000,
        help_text="Tarif livraison Intérieur du pays / Expédition nationale.",
    )
    shipping_international_fcfa = models.PositiveIntegerField(
        default=25000,
        help_text="Tarif livraison Internationale (Europe, Amérique, Afrique hors CI — DHL / Chronopost).",
    )
    shipping_international_free_threshold_fcfa = models.PositiveIntegerField(
        default=350000,
        help_text="Seuil (en FCFA) à partir duquel la livraison Internationale est offerte (0 = désactivé).",
    )
    return_window_days = models.PositiveSmallIntegerField(
        default=14,
        help_text="Délai (en jours) après livraison pendant lequel un client peut demander un retour.",
    )
    return_coupon_delay_hours = models.PositiveSmallIntegerField(
        default=24,
        help_text="Délai maximum (en heures) d'émission du coupon avoir après réception du colis dans nos locaux.",
    )
    coupon_validity_days = models.PositiveSmallIntegerField(
        default=90,
        help_text="Durée de validité (en jours) des coupons avoir émis suite à un retour.",
    )
    coupon_cashout_processing_days = models.PositiveSmallIntegerField(
        default=3,
        help_text="Délai (en jours ouvrés) de traitement et virement en argent réel après demande de retrait d'un coupon.",
    )
    shipping_periphery_communes = models.CharField(
        max_length=400,
        default="yopougon,abobo,bingerville,anyama,grand-bassam,songon",
        blank=True,
        help_text="Communes d'Abidjan périphérique séparées par des virgules.",
    )
    defer_non_urgent_emails = models.BooleanField(
        default=False,
        help_text="Si activé, les e-mails non urgents (Bienvenue, Newsletter, Drops, Alertes équipe) sont mis en file d'attente différée au lieu d'être envoyés instantanément.",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Coordonnées de l'entreprise"
        verbose_name_plural = "Coordonnées de l'entreprise"

    def __str__(self):
        return f"Coordonnées {self.company_name}"

    @classmethod
    def get_solo(cls) -> "CompanySettings":
        obj = cls.objects.first()
        if obj is None:
            obj = cls.objects.create()
        return obj


class SizeGuideEntry(models.Model):
    """Entrées dynamiques du Guide des Tailles ETSLE pilotées depuis le Back-Office."""

    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)

    class CategoryChoices(models.TextChoices):
        TOPS = "TOPS", "Hauts / Hoodies & Tees 540 GSM"
        BOTTOMS = "BOTTOMS", "Pantalons / Cargos"
        OUTERWEAR = "OUTERWEAR", "Manteaux & Vestes Architecturales"
        FOOTWEAR = "FOOTWEAR", "Footwear (Pointures EU / US / cm)"

    category = models.CharField(
        max_length=20,
        choices=CategoryChoices.choices,
        default=CategoryChoices.TOPS,
        db_index=True,
    )
    size_label = models.CharField(max_length=32, help_text="Ex: S, M, L, XL ou EU 42")
    chest_cm = models.CharField(max_length=40, blank=True, help_text="Poitrine (cm)")
    length_cm = models.CharField(max_length=40, blank=True, help_text="Longueur totale (cm)")
    shoulder_cm = models.CharField(max_length=40, blank=True, help_text="Largeur épaules (cm)")
    waist_cm = models.CharField(max_length=40, blank=True, help_text="Tour de taille (cm)")
    hip_cm = models.CharField(max_length=40, blank=True, help_text="Hanches (cm)")
    inseam_cm = models.CharField(max_length=40, blank=True, help_text="Entrejambe (cm)")
    eu_size = models.CharField(max_length=20, blank=True, help_text="Pointure EU")
    us_size = models.CharField(max_length=20, blank=True, help_text="Équivalent US")
    foot_length_cm = models.CharField(max_length=40, blank=True, help_text="Longueur pied (cm)")
    fit_advice = models.CharField(
        max_length=220,
        blank=True,
        help_text="Conseil de coupe (ex: Oversize boxy 540 GSM)",
    )
    display_order = models.PositiveSmallIntegerField(default=0, db_index=True)
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Entrée Guide des Tailles"
        verbose_name_plural = "Guide des Tailles"
        ordering = ["category", "display_order", "id"]

    def __str__(self):
        return f"[{self.category}] {self.size_label}"


class DropEvent(models.Model):
    """Calendrier des Drops à venir, lancements actifs et Archives Sold Out."""

    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)

    class StatusChoices(models.TextChoices):
        UPCOMING = "UPCOMING", "À venir (Countdown + Alerte VIP)"
        LIVE = "LIVE", "Disponible maintenant"
        SOLD_OUT = "SOLD_OUT", "Archive Sold Out"

    title = models.CharField(max_length=160)
    slug = models.SlugField(max_length=180, unique=True, db_index=True)
    code = models.CharField(max_length=60, default="DROP 01", blank=True)
    subtitle = models.CharField(max_length=240, blank=True)
    description = models.TextField(blank=True)
    image_url = models.CharField(max_length=600, blank=True)
    release_date = models.DateTimeField(null=True, blank=True, db_index=True)
    status = models.CharField(
        max_length=20,
        choices=StatusChoices.choices,
        default=StatusChoices.UPCOMING,
        db_index=True,
    )
    limited_quantity = models.PositiveIntegerField(
        default=50,
        help_text="Nombre de pièces numérotées pour ce drop.",
    )
    collection_slug = models.CharField(
        max_length=120,
        blank=True,
        help_text="Slug de la collection liée (ex: streetwear ou gothique).",
    )
    is_featured = models.BooleanField(default=False, db_index=True)
    display_order = models.PositiveSmallIntegerField(default=0, db_index=True)
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Drop & Archive"
        verbose_name_plural = "Drops & Archives"
        ordering = ["-is_featured", "display_order", "-release_date", "-created_at"]

    def __str__(self):
        return f"[{self.status}] {self.title}"


class HeroFigurine(models.Model):
    """Socle / Figurine 3D du Hero Immersif représentant un univers ou une page clé."""

    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    key = models.SlugField(max_length=80, unique=True, db_index=True)
    badge = models.CharField(max_length=80)
    title = models.CharField(max_length=150)
    subtitle = models.CharField(max_length=255, blank=True)
    description = models.TextField(blank=True)
    target_url = models.CharField(max_length=300, default="/shop")
    cta_label = models.CharField(max_length=80, default="Explorer l'univers")
    model_url = models.CharField(max_length=500, default="/models/estle-samurai.glb")
    accent_color = models.CharField(max_length=20, default="#9A8253")
    display_order = models.PositiveSmallIntegerField(default=10, db_index=True)
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Figurine 3D Hero"
        verbose_name_plural = "Figurines 3D Hero"
        ordering = ["display_order", "id"]

    def __str__(self):
        return f"[{self.display_order}] {self.badge} — {self.title}"


class DropSubscriber(models.Model):
    """Inscrits aux alertes VIP d'un Drop à venir."""

    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    drop = models.ForeignKey(
        DropEvent,
        on_delete=models.CASCADE,
        related_name="subscribers",
    )
    email = models.EmailField(max_length=180, db_index=True)
    phone = models.CharField(max_length=40, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Inscrit Alerte Drop VIP"
        verbose_name_plural = "Inscrits Alertes Drops VIP"
        unique_together = ("drop", "email")
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.email} -> {self.drop.code}"


class EditorialCampaign(models.Model):
    """Campagne Éditoriale de mode (Lookbook haute couture) gérée depuis l'administration."""

    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    collection = models.ForeignKey(
        Collection,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="editorial_campaigns",
    )
    code = models.CharField(max_length=60, default="CAMPAGNE 01")
    title = models.CharField(max_length=160)
    slug = models.SlugField(max_length=160, unique=True, db_index=True)
    season = models.CharField(max_length=100, default="AUTOMNE — HIVER 2026")
    subtitle = models.CharField(max_length=255, blank=True)
    manifesto = models.TextField(blank=True)
    editorial_quote = models.CharField(max_length=255, blank=True)
    cover_image = models.CharField(max_length=500)
    video_url = models.CharField(max_length=500, blank=True)
    location = models.CharField(max_length=160, default="ABIDJAN, CÔTE D'IVOIRE")
    photographer = models.CharField(max_length=140, blank=True, default="Atelier Visuel ETSLE")
    art_director = models.CharField(max_length=140, blank=True, default="Direction Artistique ETSLE")
    stylist = models.CharField(max_length=140, blank=True, default="Maison ETSLE")
    models_cast = models.CharField(max_length=255, blank=True)
    accent_color = models.CharField(max_length=20, default="#9A8253")
    display_order = models.PositiveSmallIntegerField(default=1, db_index=True)
    is_featured = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Campagne Éditoriale"
        verbose_name_plural = "Campagnes Éditoriales"
        ordering = ["-is_featured", "display_order", "-created_at"]

    def __str__(self):
        return f"[{self.code}] {self.title}"


class EditorialShot(models.Model):
    """Planche photographique d'une Campagne Éditoriale, optionnellement reliée à un Look 360°."""

    class LayoutVariant(models.TextChoices):
        FULL = "FULL", "Pleine largeur"
        PORTRAIT = "PORTRAIT", "Portrait"
        LANDSCAPE = "LANDSCAPE", "Paysage"
        DIPTYCH = "DIPTYCH", "Diptyque"

    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    campaign = models.ForeignKey(
        EditorialCampaign,
        on_delete=models.CASCADE,
        related_name="shots",
    )
    image_url = models.CharField(max_length=500)
    layout_variant = models.CharField(
        max_length=24,
        choices=LayoutVariant.choices,
        default=LayoutVariant.PORTRAIT,
    )
    plate_code = models.CharField(max_length=40, default="PLANCHE 01")
    title = models.CharField(max_length=160, blank=True)
    caption = models.TextField(blank=True)
    look = models.ForeignKey(
        Look,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="editorial_shots",
    )
    display_order = models.PositiveSmallIntegerField(default=1, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Planche Éditoriale"
        verbose_name_plural = "Planches Éditoriales"
        ordering = ["display_order", "id"]

    def __str__(self):
        return f"{self.campaign.code} • {self.plate_code}"


class QueuedEmail(models.Model):
    """
    File d'attente d'e-mails différés (non-urgents ou en échec temporaire de quota SMTP Brevo).
    Permet de renvoyer proprement les e-mails en attente une fois le quota réinitialisé, sans perte.
    """

    class StatusChoices(models.TextChoices):
        PENDING = "PENDING", "En attente"
        SENT = "SENT", "Envoyé"
        FAILED = "FAILED", "Échec définitif"

    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    to_emails = models.TextField(help_text="Destinataire(s) séparés par des virgules")
    subject = models.CharField(max_length=255)
    html_body = models.TextField()
    reply_to = models.CharField(max_length=255, blank=True, default="")
    category = models.CharField(
        max_length=40,
        default="GENERAL",
        db_index=True,
        help_text="Ex: WELCOME, NEWSLETTER, DROP, ORDER, RMA, STOCK_ALERT, SECURITY",
    )
    status = models.CharField(
        max_length=16,
        choices=StatusChoices.choices,
        default=StatusChoices.PENDING,
        db_index=True,
    )
    attempts = models.PositiveSmallIntegerField(default=0)
    last_error = models.TextField(blank=True, default="")
    sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "E-mail en file d'attente"
        verbose_name_plural = "File d'attente E-mails"
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"[{self.status}] {self.category} → {self.to_emails[:60]}"


class DailyEmailUsage(models.Model):
    """Compteur journalier (UTC) des e-mails envoyés via Brevo afin de réserver un quota prioritaire aux OTP et mots de passe."""

    date = models.DateField(unique=True, db_index=True)
    sent_count = models.PositiveIntegerField(default=0)
    critical_sent_count = models.PositiveIntegerField(default=0)
    secondary_sent_count = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Quota E-mail Journalier"
        verbose_name_plural = "Quotas E-mails Journaliers"
        ordering = ["-date"]

    def __str__(self):
        return f"{self.date} : {self.sent_count} envoyés ({self.critical_sent_count} prioritaires)"







