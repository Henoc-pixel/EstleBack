from datetime import datetime
from typing import Annotated, Any, List, Optional
from pydantic import AliasChoices, BaseModel, BeforeValidator, ConfigDict, Field


def _to_uid_str(v: Any) -> str:
    return str(v)


UidField = Annotated[
    str,
    BeforeValidator(_to_uid_str),
    Field(validation_alias=AliasChoices("uid", "id")),
]


class ProductImageSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UidField
    media_id: Optional[str] = None
    chemin_relatif: Optional[str] = None
    image_url: str
    view_type: str
    caption: str
    display_order: int


class ProductVariantSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UidField
    size: str
    color_name: str
    color_hex: str
    stock: int
    sku_variant: str


class CollectionSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UidField
    code: str
    name: str
    slug: str
    subtitle: str
    description: str
    editorial_quote: str
    hero_image: str
    secondary_image: str
    theme_preset: str = "LIGHT"
    accent_color: str
    showcase_index: int
    shader_type: str
    hero_model_url: str = "/models/estle-samurai.glb"
    show_in_hero: bool = True
    is_featured: bool
    is_active: bool = True
    product_count: int = 0
    look_count: int = 0


class ProductSubCategorySchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UidField
    universe: str
    name: str
    slug: str
    display_order: int = 0
    is_active: bool = True
    product_count: int = 0


class AdminSubCategoryWriteSchema(BaseModel):
    universe: str = "CLOTHING"
    name: str = Field(..., min_length=2, max_length=120)
    slug: Optional[str] = None
    display_order: int = Field(default=0, ge=0, le=999)
    is_active: bool = True


class ProductSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UidField
    collection_id: str
    collection_name: str
    collection_slug: str
    category: str
    product_universe: str = "CLOTHING"
    subcategory_id: Optional[str] = None
    subcategory_name: Optional[str] = None
    subcategory_slug: Optional[str] = None
    name: str
    slug: str
    sku: str
    price_fcfa: int
    compare_at_price_fcfa: Optional[int] = None
    short_description: str
    description: str
    fabric_specs: str
    cut_specs: str
    care_instructions: str
    shader_preset: str
    is_new_arrival: bool
    is_recent: bool = False
    is_featured: bool
    is_out_of_stock_override: bool
    is_active: bool
    in_stock: bool
    total_stock: int
    average_rating: float = 0.0
    review_count: int = 0
    primary_image: str
    secondary_image: str
    images: List[ProductImageSchema]
    variants: List[ProductVariantSchema]
    created_at: datetime


class CollectionDetailSchema(CollectionSchema):
    products: List[ProductSchema]
    looks: List["LookOutSchema"] = []


class PaymentMethodConfigSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UidField
    code: str
    name: str
    description: str
    instructions: str
    badge_label: str
    is_active: bool
    display_order: int


class SiteContentSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UidField
    key: str
    section: str = "GENERAL"
    title: str
    subtitle: str
    body: str
    cta_label: str
    display_order: int = 0
    is_active: bool = True
    updated_at: datetime


# --- COMMANDES CÔTE D'IVOIRE ---
class OrderItemCreateSchema(BaseModel):
    product_id: str
    variant_id: Optional[str] = None
    size: str = "L"
    color_name: str = "Obsidian Black"
    quantity: int = Field(..., ge=1)


class OrderCreateSchema(BaseModel):
    email: str = Field(..., pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    full_name: str = Field(..., min_length=2)
    phone: str = Field(..., min_length=8)
    delivery_zone_type: str = "ABIDJAN"  # ABIDJAN | INTERIEUR
    city: str = "Abidjan"
    commune: str = "Cocody"
    address_details: str = Field(..., min_length=3)
    landmark: str = ""
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    payment_method: str = "WAVE"
    payment_reference: str = ""
    promo_code: str = ""
    notes: str = ""
    cgv_accepted: bool = True
    cgv_version: str = Field(default="2026.1", max_length=32)
    idempotency_key: str = Field(default="", max_length=120)
    items: List[OrderItemCreateSchema]


class OrderItemOutSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UidField
    product_id: Optional[str] = None
    variant_id: Optional[str] = None
    product_name: str
    product_slug: str
    image_url: str
    size: str
    color_name: str
    unit_price_fcfa: int
    quantity: int
    subtotal_fcfa: int


class OrderOutSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UidField
    order_number: str
    email: str
    full_name: str
    phone: str
    delivery_zone_type: str
    city: str
    commune: str
    address_details: str
    landmark: str = ""
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    payment_method: str
    payment_reference: str
    payment_gateway_ref: str = ""
    payment_checkout_url: str = ""
    payment_status: str
    status: str
    promo_code: str = ""
    discount_fcfa: int = 0
    subtotal_fcfa: int
    shipping_fee_fcfa: int
    total_fcfa: int
    carrier_name: str = ""
    tracking_number: str = ""
    tracking_url: str = ""
    notes: str
    delivered_at: Optional[datetime] = None
    created_at: datetime
    items: List[OrderItemOutSchema]


# --- NOTES & AVIS CLIENTS (MODÉRATION ADMIN & DÉLAI 30 JOURS) ---
class ReviewCreateSchema(BaseModel):
    order_item_id: str
    rating: int = Field(..., ge=1, le=5)
    title: str = Field(default="", max_length=140)
    comment: str = Field(..., min_length=5, max_length=1500)


class ReviewOutSchema(BaseModel):
    id: UidField
    product_id: str
    product_name: str
    product_slug: str
    product_image: str
    order_number: str
    author_name: str
    author_email: str = ""
    rating: int
    title: str
    comment: str
    status: str
    moderation_note: str = ""
    moderated_by_email: str = ""
    moderated_at: Optional[datetime] = None
    created_at: datetime


class EligibleReviewItemSchema(BaseModel):
    order_item_id: str
    order_number: str
    size: str
    color_name: str
    delivered_at: datetime
    days_remaining: int


class ProductReviewsSummarySchema(BaseModel):
    average_rating: float
    review_count: int
    distribution: dict
    reviews: List[ReviewOutSchema]
    can_review: bool
    eligible_items: List[EligibleReviewItemSchema]
    my_reviews: List[ReviewOutSchema]


class AdminReviewModerateSchema(BaseModel):
    status: str = Field(..., pattern=r"^(APPROVED|REJECTED|PENDING)$")
    moderation_note: str = Field(default="", max_length=255)


# --- ADMIN CRUD SCHEMAS ---
class AdminImageInputSchema(BaseModel):
    media_id: Optional[str] = None
    image_url: str = ""
    view_type: str = "FRONT"
    caption: str = ""
    display_order: int = 0


class AdminVariantInputSchema(BaseModel):
    id: Optional[str] = None
    size: str
    color_name: str = "Obsidian Black"
    color_hex: str = "#080808"
    stock: int = Field(default=10, ge=0)


class AdminProductWriteSchema(BaseModel):
    collection_id: str
    category: Optional[str] = None
    subcategory_id: Optional[str] = None
    name: str
    slug: Optional[str] = None
    sku: Optional[str] = None
    price_fcfa: int = Field(..., gt=0)
    compare_at_price_fcfa: Optional[int] = None
    short_description: str = ""
    description: str
    fabric_specs: str = "Coton lourd 520 GSM • Teinture obsidienne"
    cut_specs: str = "Coupe Architecturale Oversize"
    care_instructions: str = "Lavage à froid 30°C à l'envers"
    shader_preset: str = "cloth"
    is_new_arrival: bool = False
    is_featured: bool = True
    is_out_of_stock_override: bool = False
    is_active: bool = True
    images: List[AdminImageInputSchema] = []
    variants: List[AdminVariantInputSchema] = []


class AdminVariantStockPatchSchema(BaseModel):
    stock: int = Field(..., ge=0, le=99999)
    reason: str = Field("", max_length=160)
    notify_alerts: bool = True


class AdminBulkRestockSchema(BaseModel):
    variant_ids: List[str] = Field(..., min_length=1, max_length=200)
    mode: str = Field("ADD", pattern=r"^(ADD|SET)$")
    quantity: int = Field(..., ge=-9999, le=99999)
    reason: str = Field("Réapprovisionnement atelier", max_length=160)
    notify_alerts: bool = True


class AdminReturnMarkReceivedSchema(BaseModel):
    restock_item: bool = True
    notify_alerts: bool = True


class AdminCollectionWriteSchema(BaseModel):
    code: str = "01 — STREETWEAR"
    name: str
    slug: Optional[str] = None
    subtitle: str = ""
    description: str
    editorial_quote: str = ""
    hero_image: str
    secondary_image: str = ""
    theme_preset: str = "LIGHT"
    accent_color: str = "#0E2920"
    showcase_index: int = 1
    shader_type: str = "cloth"
    hero_model_url: str = "/models/estle-samurai.glb"
    show_in_hero: bool = True
    is_featured: bool = True
    is_active: bool = True


class AdminOrderStatusPatchSchema(BaseModel):
    status: str
    payment_status: Optional[str] = None
    carrier_name: Optional[str] = None
    tracking_number: Optional[str] = None
    tracking_url: Optional[str] = None


class AdminSiteContentPatchSchema(BaseModel):
    section: str = "GENERAL"
    title: str
    subtitle: str = ""
    body: str
    cta_label: str = ""
    display_order: int = 0
    is_active: bool = True


class SiteAnnouncementOutSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UidField
    title: str
    message: str
    link_url: str
    link_label: str
    display_style: str
    theme_color: str
    placement: str
    display_order: int
    is_active: bool
    created_at: datetime


class SiteAnnouncementWriteSchema(BaseModel):
    title: str = Field(default="ANNONCE", max_length=80)
    message: str = Field(..., min_length=3, max_length=320)
    link_url: str = ""
    link_label: str = ""
    display_style: str = Field(default="MARQUEE", pattern=r"^(MARQUEE|BANNER|POPUP)$")
    theme_color: str = Field(default="OBSIDIAN", pattern=r"^(OBSIDIAN|PINE|GOLD|CRIMSON)$")
    placement: str = Field(default="GLOBAL", pattern=r"^(GLOBAL|HOME|SHOP)$")
    display_order: int = 0
    is_active: bool = True


class FaqItemOutSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UidField
    question: str
    answer: str
    category: str
    display_order: int
    is_active: bool
    created_at: datetime


class FaqItemWriteSchema(BaseModel):
    question: str = Field(..., min_length=4, max_length=260)
    answer: str = Field(..., min_length=4)
    category: str = "GÉNÉRAL"
    display_order: int = 0
    is_active: bool = True


class BrandNewsOutSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UidField
    category: str
    title: str
    excerpt: str
    body: str
    image_url: str
    event_date: str
    location: str
    cta_label: str
    cta_url: str
    is_featured: bool
    display_order: int
    is_active: bool
    created_at: datetime


class BrandNewsWriteSchema(BaseModel):
    category: str = Field(
        default="ANNONCE",
        pattern=r"^(ARRIVAGE|EVENEMENT|BOUTIQUE|ANNONCE|COLLAB)$",
    )
    title: str = Field(..., min_length=3, max_length=180)
    excerpt: str = Field(..., min_length=5, max_length=320)
    body: str = ""
    image_url: str = ""
    event_date: str = ""
    location: str = ""
    cta_label: str = ""
    cta_url: str = ""
    is_featured: bool = False
    display_order: int = 0
    is_active: bool = True


class AdminPaymentToggleSchema(BaseModel):
    is_active: bool
    badge_label: Optional[str] = None
    instructions: Optional[str] = None


class LookPieceOutSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UidField
    role: str
    product_id: Optional[str] = None
    product_slug: Optional[str] = None
    name: str
    price_fcfa: int
    image: str
    product: Optional[ProductSchema] = None


class LookOutSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UidField
    index: int
    collection_id: Optional[str] = None
    collection_name: Optional[str] = None
    collection_slug: Optional[str] = None
    code: str
    title: str
    season: str
    silhouette_image: str
    back_silhouette_image: str = ""
    styling_notes: str
    coordinates: str
    display_order: int
    is_active: bool
    pieces: List[LookPieceOutSchema] = []


class AdminLookPieceWriteSchema(BaseModel):
    id: Optional[str] = None
    role: str = "TOP"
    product_id: Optional[str] = None
    fallback_name: str = ""
    fallback_price_fcfa: int = 0
    fallback_image: str = ""
    order: int = 0


class AdminLookWriteSchema(BaseModel):
    collection_id: Optional[str] = None
    code: str = "LOOK 01"
    title: str
    season: str = "AW26 • ABIDJAN STUDIO"
    silhouette_image: str
    back_silhouette_image: str = ""
    styling_notes: str = ""
    coordinates: str = "5.3599° N • 4.0083° W"
    display_order: int = 0
    is_active: bool = True
    pieces: List[AdminLookPieceWriteSchema] = []


CollectionDetailSchema.model_rebuild()


# --- CODES PROMO, WISHLIST, SUIVI, RETOURS RMA, ALERTES STOCK, NEWSLETTER ---
class PromoAssignedUserSchema(BaseModel):
    id: str
    email: str
    full_name: str = ""


class PromoCodeOutSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UidField
    code: str
    description: str
    discount_type: str
    discount_value: int
    min_order_fcfa: int
    max_uses: int
    max_uses_per_customer: int = 0
    uses_count: int
    expires_at: Optional[datetime] = None
    is_active: bool
    is_exclusive: bool = False
    assigned_users: List[PromoAssignedUserSchema] = []
    created_at: datetime


class PromoCodeWriteSchema(BaseModel):
    code: str = Field(..., min_length=2, max_length=40)
    description: str = ""
    discount_type: str = Field(default="PERCENT", pattern=r"^(PERCENT|FIXED|FREE_SHIPPING)$")
    discount_value: int = Field(default=10, ge=0)
    min_order_fcfa: int = Field(default=0, ge=0)
    max_uses: int = Field(default=0, ge=0)
    max_uses_per_customer: int = Field(default=0, ge=0)
    expires_at: Optional[datetime] = None
    is_active: bool = True
    assigned_user_ids: List[str] = []


class CustomerCouponItemSchema(BaseModel):
    id: str
    code: str
    description: str
    source: str  # "RETURN" | "ASSIGNED"
    discount_type: str
    discount_value: int
    min_order_fcfa: int = 0
    max_uses: int = 0
    max_uses_per_customer: int = 0
    uses_count: int = 0
    customer_uses_count: int = 0
    expires_at: Optional[datetime] = None
    is_active: bool = True
    status_badge: str  # "DISPONIBLE" | "UTILISÉ" | "GELÉ" | "TRANSFÉRÉ" | "EXPIRÉ" | "INACTIF"
    return_id: Optional[str] = None
    order_number: str = ""
    item_label: str = ""
    cashout_status: str = "NONE"
    cashout_transfer_reference: str = ""
    created_at: datetime


class PromoValidateInSchema(BaseModel):
    code: str
    subtotal_fcfa: int = Field(..., ge=0)
    shipping_fee_fcfa: int = Field(default=0, ge=0)
    email: str = ""


class PromoValidateOutSchema(BaseModel):
    valid: bool
    code: str
    discount_type: str
    discount_fcfa: int
    free_shipping: bool
    message: str


class OrderTrackInSchema(BaseModel):
    order_number: str = Field(..., min_length=4)
    contact: str = Field(..., min_length=4)  # email ou téléphone


class ReturnRequestCreateSchema(BaseModel):
    request_type: str = Field(default="COUPON", pattern=r"^(EXCHANGE|COUPON|REFUND)$")
    order_item_id: Optional[str] = None
    quantity: int = Field(default=1, ge=1, le=20)
    reason: str = Field(..., min_length=3, max_length=200)
    desired_size: str = ""
    details: str = ""


class ReturnRequestOutSchema(BaseModel):
    id: UidField
    order_id: str
    order_number: str
    order_item_id: Optional[str] = None
    quantity: int = 1
    item_label: str = ""
    refund_amount_fcfa: int = 0
    issued_coupon_code: str = ""
    coupon_issued_at: Optional[datetime] = None
    coupon_is_used: bool = False
    coupon_is_active: bool = False
    coupon_expires_at: Optional[datetime] = None
    item_received_in_premises: bool = False
    item_received_at: Optional[datetime] = None
    item_received_by: str = ""
    cashout_status: str = "NONE"
    cashout_method: str = ""
    cashout_account_name: str = ""
    cashout_account_details: str = ""
    cashout_requested_at: Optional[datetime] = None
    cashout_processed_at: Optional[datetime] = None
    cashout_transfer_reference: str = ""
    cashout_admin_note: str = ""
    customer_name: str
    customer_email: str
    request_type: str
    reason: str
    desired_size: str
    details: str
    status: str
    admin_note: str
    created_at: datetime


class AdminReturnPatchSchema(BaseModel):
    status: str = Field(..., pattern=r"^(PENDING|APPROVED|REJECTED|COMPLETED)$")
    admin_note: str = ""
    issue_coupon: bool = False


class ReturnCashoutRequestSchema(BaseModel):
    cashout_method: str = Field(..., pattern=r"^(WAVE|ORANGE_MONEY|MTN_MOMO|MOOV_MONEY|BANK_TRANSFER)$")
    cashout_account_name: str = Field(..., min_length=2, max_length=150)
    cashout_account_details: str = Field(..., min_length=6, max_length=200)


class AdminReturnCashoutPatchSchema(BaseModel):
    cashout_status: str = Field(..., pattern=r"^(APPROVED|TRANSFERRED|REJECTED)$")
    cashout_transfer_reference: str = Field("", max_length=120)
    cashout_admin_note: str = Field("", max_length=255)


class StockAlertCreateSchema(BaseModel):
    product_id: str
    size: str = ""
    email: str = Field(..., pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    phone: str = ""


class NewsletterSubscribeSchema(BaseModel):
    email: str = Field(..., pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    source: str = "footer"


class NewsletterOutSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UidField
    email: str
    source: str
    is_active: bool
    created_at: datetime


class CompanySettingsOutSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UidField
    company_name: str
    contact_email: str
    form_recipient_email: str
    phone_display: str
    whatsapp_number: str
    whatsapp_message: str
    address: str
    short_address: str
    gps_coordinates: str
    opening_hours: str
    instagram_handle: str
    instagram_url: str
    tiktok_handle: str
    tiktok_url: str
    facebook_url: str = ""
    x_url: str = ""
    youtube_url: str = ""
    snapchat_url: str = ""
    linkedin_url: str = ""
    shipping_free_threshold_fcfa: int = 180000
    shipping_abidjan_center_fcfa: int = 2000
    shipping_abidjan_periphery_fcfa: int = 3000
    shipping_interior_fcfa: int = 5000
    shipping_international_fcfa: int = 25000
    shipping_international_free_threshold_fcfa: int = 350000
    shipping_periphery_communes: str = "yopougon,abobo,bingerville,anyama,grand-bassam,songon"
    return_window_days: int = 14
    return_coupon_delay_hours: int = 24
    coupon_validity_days: int = 90
    coupon_cashout_processing_days: int = 3
    updated_at: datetime


class CompanySettingsWriteSchema(BaseModel):
    company_name: str = Field("ETSLE", min_length=1, max_length=120)
    contact_email: str = Field(..., min_length=3, max_length=180)
    form_recipient_email: str = Field(..., min_length=3, max_length=400)
    phone_display: str = Field(..., min_length=3, max_length=60)
    whatsapp_number: str = Field(..., min_length=6, max_length=30)
    whatsapp_message: str = Field(
        "Bonjour la Conciergerie ETSLE, je souhaite obtenir un renseignement.",
        max_length=320,
    )
    address: str = Field(..., min_length=3, max_length=255)
    short_address: str = Field(..., min_length=3, max_length=200)
    gps_coordinates: str = Field("", max_length=80)
    opening_hours: str = Field("", max_length=160)
    instagram_handle: str = Field("", max_length=80)
    instagram_url: str = Field("", max_length=300)
    tiktok_handle: str = Field("", max_length=80)
    tiktok_url: str = Field("", max_length=300)
    facebook_url: str = Field("", max_length=300)
    x_url: str = Field("", max_length=300)
    youtube_url: str = Field("", max_length=300)
    snapchat_url: str = Field("", max_length=300)
    linkedin_url: str = Field("", max_length=300)
    shipping_free_threshold_fcfa: int = Field(180000, ge=0)
    shipping_abidjan_center_fcfa: int = Field(2000, ge=0)
    shipping_abidjan_periphery_fcfa: int = Field(3000, ge=0)
    shipping_interior_fcfa: int = Field(5000, ge=0)
    shipping_international_fcfa: int = Field(25000, ge=0)
    shipping_international_free_threshold_fcfa: int = Field(350000, ge=0)
    shipping_periphery_communes: str = Field(
        "yopougon,abobo,bingerville,anyama,grand-bassam,songon",
        max_length=400,
    )
    return_window_days: int = Field(14, ge=1, le=90)
    return_coupon_delay_hours: int = Field(24, ge=1, le=168)
    coupon_validity_days: int = Field(90, ge=7, le=730)
    coupon_cashout_processing_days: int = Field(3, ge=1, le=30)


class SizeGuideOutSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UidField
    category: str
    size_label: str
    chest_cm: str
    length_cm: str
    shoulder_cm: str
    waist_cm: str
    hip_cm: str
    inseam_cm: str
    eu_size: str
    us_size: str
    foot_length_cm: str
    fit_advice: str
    display_order: int
    is_active: bool
    created_at: datetime


class SizeGuideWriteSchema(BaseModel):
    category: str = Field(..., pattern=r"^(TOPS|BOTTOMS|OUTERWEAR|FOOTWEAR)$")
    size_label: str = Field(..., min_length=1, max_length=32)
    chest_cm: str = Field("", max_length=40)
    length_cm: str = Field("", max_length=40)
    shoulder_cm: str = Field("", max_length=40)
    waist_cm: str = Field("", max_length=40)
    hip_cm: str = Field("", max_length=40)
    inseam_cm: str = Field("", max_length=40)
    eu_size: str = Field("", max_length=20)
    us_size: str = Field("", max_length=20)
    foot_length_cm: str = Field("", max_length=40)
    fit_advice: str = Field("", max_length=220)
    display_order: int = 0
    is_active: bool = True


class DropEventOutSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UidField
    title: str
    slug: str
    code: str
    subtitle: str
    description: str
    image_url: str
    release_date: Optional[datetime] = None
    status: str
    limited_quantity: int
    collection_slug: str
    is_featured: bool
    display_order: int
    is_active: bool
    subscriber_count: int = 0
    created_at: datetime


class DropEventWriteSchema(BaseModel):
    title: str = Field(..., min_length=2, max_length=160)
    slug: str = ""
    code: str = Field("DROP 01", max_length=60)
    subtitle: str = Field("", max_length=240)
    description: str = ""
    image_url: str = Field("", max_length=600)
    release_date: Optional[datetime] = None
    status: str = Field("UPCOMING", pattern=r"^(UPCOMING|LIVE|SOLD_OUT)$")
    limited_quantity: int = Field(50, ge=0)
    collection_slug: str = Field("", max_length=120)
    is_featured: bool = False
    display_order: int = 0
    is_active: bool = True


class DropSubscribeSchema(BaseModel):
    email: str = Field(..., pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    phone: str = Field("", max_length=40)


class DropSubscriberOutSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UidField
    email: str
    phone: str
    created_at: datetime


class HeroFigurineOutSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UidField
    key: str
    badge: str
    title: str
    subtitle: str
    description: str
    target_url: str
    cta_label: str
    model_url: str
    accent_color: str
    display_order: int
    is_active: bool
    created_at: datetime
    updated_at: datetime


class HeroFigurineWriteSchema(BaseModel):
    key: str = Field("", max_length=80)
    badge: str = Field(..., min_length=2, max_length=80)
    title: str = Field(..., min_length=2, max_length=150)
    subtitle: str = Field("", max_length=255)
    description: str = ""
    target_url: str = Field("/shop", min_length=1, max_length=300)
    cta_label: str = Field("Explorer l'univers", min_length=1, max_length=80)
    model_url: str = Field("/models/estle-samurai.glb", min_length=1, max_length=500)
    accent_color: str = Field("#9A8253", max_length=20)
    display_order: int = Field(10, ge=0)
    is_active: bool = True


class HeroFigurinePublicSchema(BaseModel):
    id: str
    key: str
    source_type: str
    source_slug: Optional[str] = None
    collection_id: Optional[str] = None
    slot_index: int = 0
    row_index: int = 0
    side: str = "left"
    is_default_model: bool = True
    badge: str
    title: str
    subtitle: str
    description: str
    target_url: str
    cta_label: str
    model_url: str
    accent_color: str
    display_order: int
    is_active: bool
    is_starting_universe: bool = True


# --- MÉDIATHÈQUE CLOUDFLARE R2 ---
class MediaStatusOutSchema(BaseModel):
    r2_configured: bool
    storage_mode: str
    bucket_name: str
    public_url: str
    webp_quality: int
    max_image_width: int


class MediaFolderOutSchema(BaseModel):
    nom: str
    count: int


class MediaFolderCreateSchema(BaseModel):
    nom: str = Field(..., min_length=1, max_length=150)


class MediaUpdateSchema(BaseModel):
    dossier: str = Field(..., min_length=1, max_length=150)


class MediaOutSchema(BaseModel):
    id: str
    nom_original: str
    chemin_relatif: str
    url: str
    dossier: str
    taille_octets: int
    type_mime: str
    usage_count: int = 0
    created_at: datetime


class MediaListOutSchema(BaseModel):
    items: List[MediaOutSchema]
    total: int
    page: int
    page_size: int
    folders: List[MediaFolderOutSchema]
    r2_status: MediaStatusOutSchema


# --- CAMPAGNES ÉDITORIALES (LOOKBOOK LUXE) ---
class EditorialShotPieceSchema(BaseModel):
    id: str
    role: str
    name: str
    price_fcfa: int = 0
    product_slug: Optional[str] = None
    image: str = ""


class EditorialShotOutSchema(BaseModel):
    id: str
    image_url: str
    layout_variant: str = "PORTRAIT"
    plate_code: str = "PLANCHE 01"
    title: str = ""
    caption: str = ""
    display_order: int = 1
    look_id: Optional[str] = None
    look_code: Optional[str] = None
    look_title: Optional[str] = None
    look_collection_slug: Optional[str] = None
    look_pieces: List[EditorialShotPieceSchema] = []


class EditorialShotWriteSchema(BaseModel):
    image_url: str = Field(..., min_length=1, max_length=500)
    layout_variant: str = Field("PORTRAIT", max_length=24)
    plate_code: str = Field("PLANCHE 01", max_length=40)
    title: str = Field("", max_length=160)
    caption: str = ""
    look_id: Optional[str] = None
    display_order: int = Field(1, ge=0)


class EditorialCampaignOutSchema(BaseModel):
    id: str
    collection_id: Optional[str] = None
    collection_name: Optional[str] = None
    collection_slug: Optional[str] = None
    code: str
    title: str
    slug: str
    season: str
    subtitle: str
    manifesto: str
    editorial_quote: str
    cover_image: str
    video_url: str
    location: str
    photographer: str
    art_director: str
    stylist: str
    models_cast: str
    accent_color: str
    display_order: int
    is_featured: bool
    is_active: bool
    created_at: datetime
    updated_at: datetime
    shots: List[EditorialShotOutSchema] = []


class EditorialCampaignWriteSchema(BaseModel):
    collection_id: Optional[str] = None
    code: str = Field("CAMPAGNE 01", min_length=1, max_length=60)
    title: str = Field(..., min_length=2, max_length=160)
    slug: str = Field("", max_length=160)
    season: str = Field("AUTOMNE — HIVER 2026", max_length=100)
    subtitle: str = Field("", max_length=255)
    manifesto: str = ""
    editorial_quote: str = Field("", max_length=255)
    cover_image: str = Field(..., min_length=1, max_length=500)
    video_url: str = Field("", max_length=500)
    location: str = Field("ABIDJAN, CÔTE D'IVOIRE", max_length=160)
    photographer: str = Field("Atelier Visuel ETSLE", max_length=140)
    art_director: str = Field("Direction Artistique ETSLE", max_length=140)
    stylist: str = Field("Maison ETSLE", max_length=140)
    models_cast: str = Field("", max_length=255)
    accent_color: str = Field("#9A8253", max_length=20)
    display_order: int = Field(1, ge=0)
    is_featured: bool = False
    is_active: bool = True
    shots: List[EditorialShotWriteSchema] = []




