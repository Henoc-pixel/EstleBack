import csv
import io
import os
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import transaction
from django.db.models import Avg, Count, Q
from django.http import HttpResponse
from django.utils import timezone
from django.utils.text import slugify
from ninja import File, Form, Query, Router, UploadedFile
from ninja.errors import HttpError
from core.mailer import (
    fire_and_forget_email,
    flush_queued_emails_sync,
    get_daily_email_quota_status_sync,
    render_back_in_stock_email,
    render_drop_alert_email,
    render_newsletter_welcome_email,
    render_order_confirmation_email,
    render_rma_email,
    render_stock_alert_email,
    resolve_public_site_url,
    send_brevo_email,
    send_brevo_email_sync,
    send_or_defer_email,
)
from core.turnstile import verify_turnstile_token
from core.uid_utils import get_optional_by_uid, parse_uuid
from accounts.auth_helpers import (
    AsyncAdminAuthBearer,
    AsyncAuthBearer,
    create_notification,
    decode_token,
    optional_authenticate_request,
    record_audit,
    require_permission,
)
from django.contrib.auth import get_user_model
from .models import (
    BrandNewsPost,
    Collection,
    CompanySettings,
    DropEvent,
    DropSubscriber,
    EditorialCampaign,
    EditorialShot,
    FaqItem,
    HeroFigurine,
    Media,
    MediaFolder,
    NewsletterSubscriber,
    Order,
    OrderItem,
    PaymentMethodConfig,
    Product,
    ProductImage,
    ProductReview,
    ProductSubCategory,
    ProductVariant,
    PromoCode,
    QueuedEmail,
    ReturnRequest,
    SiteAnnouncement,
    SiteContent,
    SizeGuideEntry,
    StockAlert,
    WishlistItem,
    Look,
    LookPiece,
)
from .payments import init_payment_session, verify_jeko_signature
from .pdf_invoice import generate_order_invoice_pdf
from .r2_storage import (
    DEFAULT_HERO_GLB_SLOTS,
    DEFAULT_HERO_GLB_URL,
    delete_custom_glb_url,
    delete_from_r2,
    get_r2_status,
    is_protected_default_glb,
    sanitize_folder,
    upload_glb_to_r2,
    upload_webp_to_r2,
)
from .schemas import (
    AdminImageInputSchema,
    AdminBulkRestockSchema,
    AdminCollectionWriteSchema,
    AdminLookWriteSchema,
    AdminOrderStatusPatchSchema,
    AdminPaymentToggleSchema,
    AdminProductWriteSchema,
    AdminReturnCashoutPatchSchema,
    AdminReturnMarkReceivedSchema,
    AdminReturnPatchSchema,
    AdminReviewModerateSchema,
    AdminSiteContentPatchSchema,
    AdminSubCategoryWriteSchema,
    AdminVariantStockPatchSchema,
    BrandNewsOutSchema,
    BrandNewsWriteSchema,
    CollectionDetailSchema,
    CollectionSchema,
    CompanySettingsOutSchema,
    CompanySettingsWriteSchema,
    CustomerCouponItemSchema,
    DropEventOutSchema,
    DropEventWriteSchema,
    DropSubscribeSchema,
    DropSubscriberOutSchema,
    EditorialCampaignOutSchema,
    EditorialCampaignWriteSchema,
    FaqItemOutSchema,
    FaqItemWriteSchema,
    HeroFigurineOutSchema,
    HeroFigurinePublicSchema,
    HeroFigurineWriteSchema,
    LookOutSchema,
    MediaFolderCreateSchema,
    MediaFolderOutSchema,
    MediaListOutSchema,
    MediaOutSchema,
    MediaStatusOutSchema,
    MediaUpdateSchema,
    NewsletterOutSchema,
    NewsletterSubscribeSchema,
    OrderCreateSchema,
    OrderOutSchema,
    OrderTrackInSchema,
    PaymentMethodConfigSchema,
    ProductReviewsSummarySchema,
    ProductSchema,
    ProductSubCategorySchema,
    PromoCodeOutSchema,
    PromoCodeWriteSchema,
    PromoValidateInSchema,
    PromoValidateOutSchema,
    ReturnCashoutRequestSchema,
    ReturnRequestCreateSchema,
    ReturnRequestOutSchema,
    ReviewCreateSchema,
    ReviewOutSchema,
    SiteAnnouncementOutSchema,
    SiteAnnouncementWriteSchema,
    SiteContentSchema,
    SizeGuideOutSchema,
    SizeGuideWriteSchema,
    StockAlertCreateSchema,
)

User = get_user_model()
router = Router(tags=["ETSLE Storefront & Admin API"])

MAX_PAGE_LIMIT = 200


def _clamp_pagination(limit: int = 100, offset: int = 0, max_limit: int = MAX_PAGE_LIMIT) -> Tuple[int, int]:
    """Borne strictement limit et offset côté serveur pour éviter toute requête non paginée."""
    safe_limit = min(max(int(limit or 100), 1), max_limit)
    safe_offset = max(int(offset or 0), 0)
    return safe_offset, safe_offset + safe_limit


async def _get_rating_stats_map(product_ids: List[int]) -> Dict[int, Tuple[float, int]]:
    if not product_ids:
        return {}

    def _query():
        rows = (
            ProductReview.objects.filter(
                product_id__in=product_ids,
                status=ProductReview.StatusChoices.APPROVED,
            )
            .values("product_id")
            .annotate(avg=Avg("rating"), cnt=Count("id"))
        )
        return {
            r["product_id"]: (round(float(r["avg"] or 0.0), 1), int(r["cnt"] or 0))
            for r in rows
        }

    return await sync_to_async(_query)()


RECENT_DAYS_WINDOW = 14


def _collection_category_key(col: Collection) -> str:
    slug_low = (col.slug or "").strip().lower()
    if slug_low == "footwear-archive":
        return "FOOTWEAR"
    if slug_low == "accessories-archive":
        return "ACCESSORIES"
    return slug_low.upper() if slug_low else "STREETWEAR"


def _product_universe_for_category(category: str) -> str:
    cat = (category or "").strip().upper()
    if cat == "FOOTWEAR":
        return ProductSubCategory.UniverseChoices.FOOTWEAR
    if cat == "ACCESSORIES":
        return ProductSubCategory.UniverseChoices.ACCESSORIES
    return ProductSubCategory.UniverseChoices.CLOTHING


async def _serialize_product(
    p: Product,
    rating_map: Optional[Dict[int, Tuple[float, int]]] = None,
) -> dict:
    prefetched = getattr(p, "_prefetched_objects_cache", {})
    if "images" in prefetched:
        images = sorted(list(prefetched["images"]), key=lambda img: (img.display_order, img.id))
    else:
        images = [
            img
            async for img in ProductImage.objects.filter(product_id=p.id)
            .select_related("media")
            .order_by("display_order", "id")
        ]

    if "variants" in prefetched:
        variants = sorted(list(prefetched["variants"]), key=lambda v: v.id)
    else:
        variants = [v async for v in ProductVariant.objects.filter(product_id=p.id).order_by("id")]

    total_stock = 0 if p.is_out_of_stock_override else sum(v.stock for v in variants)
    in_stock = (not p.is_out_of_stock_override) and (total_stock > 0)

    if rating_map is not None:
        avg_rating, rev_count = rating_map.get(p.id, (0.0, 0))
    else:
        single_map = await _get_rating_stats_map([p.id])
        avg_rating, rev_count = single_map.get(p.id, (0.0, 0))

    default_img = "/images/universes/clothing.webp"
    primary_image = images[0].resolved_url if (len(images) > 0 and images[0].resolved_url) else default_img
    secondary_image = images[1].resolved_url if (len(images) > 1 and images[1].resolved_url) else primary_image

    serialized_images = [
        {
            "id": str(img.uid),
            "media_id": str(img.media.uid) if (img.media_id and img.media) else None,
            "chemin_relatif": img.media.chemin_relatif if (img.media_id and img.media) else None,
            "image_url": img.resolved_url,
            "view_type": img.view_type,
            "caption": img.caption,
            "display_order": img.display_order,
        }
        for img in images
    ]

    sub_obj = None
    if p.subcategory_id:
        if "subcategory" in getattr(p, "_state", object()).fields_cache:
            sub_obj = p.subcategory
        else:
            sub_obj = await ProductSubCategory.objects.filter(id=p.subcategory_id).afirst()

    return {
        "id": str(p.uid),
        "collection_id": str(p.collection.uid),
        "collection_name": p.collection.name,
        "collection_slug": p.collection.slug,
        "category": p.category,
        "product_universe": _product_universe_for_category(p.category),
        "subcategory_id": str(sub_obj.uid) if sub_obj else None,
        "subcategory_name": sub_obj.name if sub_obj else None,
        "subcategory_slug": sub_obj.slug if sub_obj else None,
        "name": p.name,
        "slug": p.slug,
        "sku": p.sku,
        "price_fcfa": p.price_fcfa,
        "compare_at_price_fcfa": p.compare_at_price_fcfa,
        "short_description": p.short_description,
        "description": p.description,
        "fabric_specs": p.fabric_specs,
        "cut_specs": p.cut_specs,
        "care_instructions": p.care_instructions,
        "shader_preset": p.shader_preset,
        "is_new_arrival": p.is_new_arrival,
        "is_recent": bool(
            p.is_new_arrival
            or (p.created_at and p.created_at >= timezone.now() - timedelta(days=RECENT_DAYS_WINDOW))
        ),
        "is_featured": p.is_featured,
        "is_out_of_stock_override": p.is_out_of_stock_override,
        "is_active": p.is_active,
        "in_stock": in_stock,
        "total_stock": total_stock,
        "average_rating": avg_rating,
        "review_count": rev_count,
        "primary_image": primary_image,
        "secondary_image": secondary_image,
        "images": serialized_images,
        "variants": [
            {
                "id": str(v.uid),
                "size": v.size,
                "color_name": v.color_name,
                "color_hex": v.color_hex,
                "stock": 0 if p.is_out_of_stock_override else v.stock,
                "sku_variant": v.sku_variant,
            }
            for v in variants
        ],
        "created_at": p.created_at,
    }


async def _serialize_order(order: Order) -> dict:
    prefetched = getattr(order, "_prefetched_objects_cache", {})
    if "items" in prefetched:
        raw_items = sorted(list(prefetched["items"]), key=lambda it: it.id)
    else:
        raw_items = [
            it
            async for it in OrderItem.objects.filter(order_id=order.id)
            .select_related("product", "variant")
            .order_by("id")
        ]
    items = [
        {
            "id": str(it.uid),
            "product_id": str(it.product.uid) if it.product else None,
            "variant_id": str(it.variant.uid) if it.variant else None,
            "product_name": it.product_name,
            "product_slug": it.product_slug,
            "image_url": it.image_url,
            "size": it.size,
            "color_name": it.color_name,
            "unit_price_fcfa": it.unit_price_fcfa,
            "quantity": it.quantity,
            "subtotal_fcfa": it.subtotal_fcfa,
        }
        for it in raw_items
    ]
    return {
        "id": str(order.uid),
        "order_number": order.order_number,
        "email": order.email,
        "full_name": order.full_name,
        "phone": order.phone,
        "delivery_zone_type": order.delivery_zone_type,
        "city": order.city,
        "commune": order.commune,
        "address_details": order.address_details,
        "landmark": order.landmark,
        "latitude": order.latitude,
        "longitude": order.longitude,
        "payment_method": order.payment_method,
        "payment_reference": order.payment_reference,
        "payment_gateway_ref": order.payment_gateway_ref,
        "payment_checkout_url": order.payment_checkout_url,
        "payment_status": order.payment_status,
        "status": order.status,
        "promo_code": order.promo_code,
        "discount_fcfa": order.discount_fcfa,
        "subtotal_fcfa": order.subtotal_fcfa,
        "shipping_fee_fcfa": order.shipping_fee_fcfa,
        "total_fcfa": order.total_fcfa,
        "carrier_name": order.carrier_name or "",
        "tracking_number": order.tracking_number or "",
        "tracking_url": order.tracking_url or "",
        "notes": order.notes,
        "delivered_at": order.delivered_at,
        "created_at": order.created_at,
        "items": items,
    }


async def _serialize_look(
    look: Look,
    index: int,
    rating_map: Optional[Dict[int, Tuple[float, int]]] = None,
) -> dict:
    prefetched = getattr(look, "_prefetched_objects_cache", {})
    if "pieces" in prefetched:
        pieces = sorted(list(prefetched["pieces"]), key=lambda pc: (pc.order, pc.id))
    else:
        pieces_qs = (
            LookPiece.objects.filter(look_id=look.id)
            .select_related("product", "product__collection")
            .prefetch_related("product__images", "product__variants")
            .order_by("order", "id")
        )
        pieces = [p async for p in pieces_qs]

    pieces_data = []
    for p in pieces:
        prod = p.product
        prod_data = await _serialize_product(prod, rating_map=rating_map) if prod else None
        display_name = prod.name if prod else (p.fallback_name or "Pièce ETSLE")
        display_price = prod.price_fcfa if prod else p.fallback_price_fcfa
        display_img = prod_data["primary_image"] if prod_data else (p.fallback_image or "")

        pieces_data.append({
            "id": str(p.uid),
            "role": p.role,
            "product_id": str(prod.uid) if prod else None,
            "product_slug": prod.slug if prod else None,
            "name": display_name,
            "price_fcfa": display_price,
            "image": display_img,
            "product": prod_data,
        })

    col_uid = None
    col_name = None
    col_slug = None
    if look.collection_id:
        fields_cache = getattr(look._state, "fields_cache", {})
        if "collection" in fields_cache:
            col_obj = fields_cache["collection"]
        else:
            col_obj = await Collection.objects.filter(id=look.collection_id).only("uid", "name", "slug").afirst()
        if col_obj:
            col_uid = str(col_obj.uid)
            col_name = col_obj.name
            col_slug = col_obj.slug

    return {
        "id": str(look.uid),
        "index": index,
        "collection_id": col_uid,
        "collection_name": col_name,
        "collection_slug": col_slug,
        "code": look.code,
        "title": look.title,
        "season": look.season,
        "silhouette_image": look.silhouette_image,
        "back_silhouette_image": look.back_silhouette_image or "",
        "styling_notes": look.styling_notes,
        "coordinates": look.coordinates,
        "display_order": look.display_order,
        "is_active": look.is_active,
        "pieces": pieces_data,
    }


async def _serialize_looks_batch(looks: List[Look]) -> List[dict]:
    prod_ids: List[int] = []
    for lk in looks:
        prefetched = getattr(lk, "_prefetched_objects_cache", {})
        for piece in prefetched.get("pieces", []):
            if piece.product_id:
                prod_ids.append(piece.product_id)
    rating_map = await _get_rating_stats_map(list(set(prod_ids)))
    result: List[dict] = []
    for idx, lk in enumerate(looks):
        result.append(await _serialize_look(lk, idx, rating_map=rating_map))
    return result



def _calculate_shipping_fcfa(zone_type: str, city: str, commune: str, subtotal: int) -> int:
    try:
        cfg = CompanySettings.get_solo()
        free_threshold = int(cfg.shipping_free_threshold_fcfa or 0)
        abidjan_center = int(cfg.shipping_abidjan_center_fcfa)
        abidjan_periphery = int(cfg.shipping_abidjan_periphery_fcfa)
        interior_fee = int(cfg.shipping_interior_fcfa)
        intl_fee = int(cfg.shipping_international_fcfa)
        intl_free_threshold = int(cfg.shipping_international_free_threshold_fcfa or 0)
        peripherie = {
            c.strip().lower()
            for c in (cfg.shipping_periphery_communes or "").split(",")
            if c.strip()
        }
    except Exception:
        free_threshold = 180000
        abidjan_center = 2000
        abidjan_periphery = 3000
        interior_fee = 5000
        intl_fee = 25000
        intl_free_threshold = 350000
        peripherie = {"yopougon", "abobo", "bingerville", "anyama", "grand-bassam", "songon"}

    zone = (zone_type or "ABIDJAN").strip().upper()
    if zone == "INTERNATIONAL":
        if intl_free_threshold > 0 and subtotal >= intl_free_threshold:
            return 0
        return intl_fee
    if zone == "ABIDJAN" and free_threshold > 0 and subtotal >= free_threshold:
        return 0
    if zone == "INTERIEUR" or city.lower() != "abidjan":
        return interior_fee
    if commune.strip().lower() in peripherie:
        return abidjan_periphery
    return abidjan_center


# ============================================================================
# 1. CATALOGUE PUBLIC (PRODUITS & COLLECTIONS) — 100% ASYNC
# ============================================================================

@router.get("/subcategories", response=List[ProductSubCategorySchema])
async def list_public_subcategories(
    request,
    universe: Optional[str] = None,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    start, end = _clamp_pagination(limit, offset)
    qs = ProductSubCategory.objects.filter(is_active=True)
    if universe and universe.upper() != "ALL":
        qs = qs.filter(universe=universe.upper())
    items = [s async for s in qs.order_by("universe", "display_order", "name")[start:end]]
    counts: Dict[int, int] = {}
    if items:
        sub_ids = [s.id for s in items]
        async for row in (
            Product.objects.filter(is_active=True, subcategory_id__in=sub_ids)
            .values("subcategory_id")
            .annotate(cnt=Count("id"))
        ):
            counts[row["subcategory_id"]] = row["cnt"]
    return [
        {
            "id": str(s.uid),
            "universe": s.universe,
            "name": s.name,
            "slug": s.slug,
            "display_order": s.display_order,
            "is_active": s.is_active,
            "product_count": counts.get(s.id, 0),
        }
        for s in items
    ]


@router.get("/products", response=List[ProductSchema])
async def list_products(
    request,
    category: Optional[str] = None,
    collection_slug: Optional[str] = None,
    universe: Optional[str] = None,
    subcategory_slug: Optional[str] = None,
    size: Optional[str] = None,
    color: Optional[str] = None,
    min_price: Optional[int] = None,
    max_price: Optional[int] = None,
    new_arrivals: Optional[bool] = None,
    search: Optional[str] = None,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    start, end = _clamp_pagination(limit, offset)
    qs = (
        Product.objects.filter(is_active=True)
        .select_related("collection", "subcategory")
        .prefetch_related("images__media", "variants")
    )

    if category and category.upper() != "ALL":
        qs = qs.filter(Q(category__iexact=category) | Q(collection__slug__iexact=category))
    if collection_slug and collection_slug.lower() != "all":
        qs = qs.filter(collection__slug=collection_slug)
    if universe and universe.upper() != "ALL":
        u = universe.upper()
        if u == "FOOTWEAR":
            qs = qs.filter(category__iexact="FOOTWEAR")
        elif u == "ACCESSORIES":
            qs = qs.filter(category__iexact="ACCESSORIES")
        elif u == "CLOTHING":
            qs = qs.exclude(category__iexact="FOOTWEAR").exclude(category__iexact="ACCESSORIES")
    if subcategory_slug and subcategory_slug.lower() != "all":
        qs = qs.filter(subcategory__slug__iexact=subcategory_slug)
    if min_price is not None:
        qs = qs.filter(price_fcfa__gte=min_price)
    if max_price is not None:
        qs = qs.filter(price_fcfa__lte=max_price)
    if new_arrivals is True:
        recent_cutoff = timezone.now() - timedelta(days=RECENT_DAYS_WINDOW)
        qs = qs.filter(Q(is_new_arrival=True) | Q(created_at__gte=recent_cutoff)).order_by("-created_at")
    if search:
        qs = qs.filter(
            Q(name__icontains=search)
            | Q(description__icontains=search)
            | Q(short_description__icontains=search)
            | Q(sku__icontains=search)
        )
    if size and size.upper() != "ALL":
        qs = qs.filter(variants__size__iexact=size, variants__stock__gt=0).distinct()
    if color and color.upper() != "ALL":
        qs = qs.filter(variants__color_name__icontains=color).distinct()

    products = [p async for p in qs[start:end]]
    rating_map = await _get_rating_stats_map([p.id for p in products])
    results = []
    for p in products:
        results.append(await _serialize_product(p, rating_map=rating_map))
    return results


@router.get("/products/{slug}", response=ProductSchema)
async def get_product(request, slug: str):
    try:
        p = await (
            Product.objects.select_related("collection", "subcategory")
            .prefetch_related("images__media", "variants")
            .aget(slug=slug, is_active=True)
        )
    except Product.DoesNotExist:
        raise HttpError(404, "Pièce ETSLE introuvable.")
    return await _serialize_product(p)


async def _serialize_collection(c: Collection) -> dict:
    annotated_prod = getattr(c, "annotated_product_count", None)
    annotated_look = getattr(c, "annotated_look_count", None)
    product_count = (
        int(annotated_prod)
        if annotated_prod is not None
        else await Product.objects.filter(collection_id=c.id, is_active=True).acount()
    )
    look_count = (
        int(annotated_look)
        if annotated_look is not None
        else await Look.objects.filter(collection_id=c.id, is_active=True).acount()
    )
    return {
        "id": str(c.uid),
        "code": c.code,
        "name": c.name,
        "slug": c.slug,
        "subtitle": c.subtitle,
        "description": c.description,
        "editorial_quote": c.editorial_quote,
        "hero_image": c.hero_image,
        "secondary_image": c.secondary_image,
        "theme_preset": c.theme_preset,
        "accent_color": c.accent_color,
        "showcase_index": c.showcase_index,
        "shader_type": c.shader_type,
        "hero_model_url": c.hero_model_url or "/models/estle-samurai.glb",
        "show_in_hero": bool(c.show_in_hero),
        "is_featured": c.is_featured,
        "is_active": c.is_active,
        "product_count": product_count,
        "look_count": look_count,
    }


@router.get("/collections", response=List[CollectionSchema])
async def list_collections(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    start, end = _clamp_pagination(limit, offset)
    qs = (
        Collection.objects.filter(is_active=True)
        .annotate(
            annotated_product_count=Count("products", filter=Q(products__is_active=True), distinct=True),
            annotated_look_count=Count("looks", filter=Q(looks__is_active=True), distinct=True),
        )
        .order_by("showcase_index", "id")[start:end]
    )
    out = []
    async for c in qs:
        out.append(await _serialize_collection(c))
    return out


@router.get("/collections/{slug}", response=CollectionDetailSchema)
async def get_collection_detail(request, slug: str):
    try:
        c = await Collection.objects.aget(slug=slug)
    except Collection.DoesNotExist:
        raise HttpError(404, "Collection introuvable.")

    raw_products = [
        p
        async for p in Product.objects.filter(collection_id=c.id, is_active=True)
        .select_related("collection", "subcategory")
        .prefetch_related("images__media", "variants")
    ]
    prod_rating_map = await _get_rating_stats_map([p.id for p in raw_products])
    products = [await _serialize_product(p, rating_map=prod_rating_map) for p in raw_products]

    look_qs = [
        l
        async for l in Look.objects.filter(collection_id=c.id, is_active=True)
        .select_related("collection")
        .prefetch_related(
            "pieces__product__collection",
            "pieces__product__images",
            "pieces__product__variants",
        )
        .order_by("display_order", "id")
    ]
    looks = await _serialize_looks_batch(look_qs)

    base = await _serialize_collection(c)
    base["product_count"] = len(products)
    base["look_count"] = len(looks)
    base["products"] = products
    base["looks"] = looks
    return base


@router.get("/site-content", response=List[SiteContentSchema])
async def list_site_content(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    start, end = _clamp_pagination(limit, offset)
    return [
        item
        async for item in SiteContent.objects.filter(is_active=True).order_by(
            "section", "display_order", "key"
        )[start:end]
    ]


@router.get("/announcements", response=List[SiteAnnouncementOutSchema])
async def list_public_announcements(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    start, end = _clamp_pagination(limit, offset)
    return [
        a
        async for a in SiteAnnouncement.objects.filter(is_active=True).order_by(
            "display_order", "-created_at"
        )[start:end]
    ]


@router.get("/faqs", response=List[FaqItemOutSchema])
async def list_public_faqs(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    start, end = _clamp_pagination(limit, offset)
    return [
        f
        async for f in FaqItem.objects.filter(is_active=True).order_by(
            "display_order", "id"
        )[start:end]
    ]


@router.get("/brand-news", response=List[BrandNewsOutSchema])
async def list_public_brand_news(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    start, end = _clamp_pagination(limit, offset)
    return [
        n
        async for n in BrandNewsPost.objects.filter(is_active=True).order_by(
            "-is_featured", "display_order", "-created_at"
        )[start:end]
    ]


@router.get("/brand-news/{news_id}", response=BrandNewsOutSchema)
async def get_public_brand_news_detail(request, news_id: str):
    news_uid = parse_uuid(news_id, "Article du Journal introuvable.")
    post = await BrandNewsPost.objects.filter(uid=news_uid, is_active=True).afirst()
    if not post:
        raise HttpError(404, "Article du Journal introuvable.")
    return post


@router.get("/payment-methods", response=List[PaymentMethodConfigSchema])
async def list_payment_methods(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    start, end = _clamp_pagination(limit, offset)
    return [
        pm
        async for pm in PaymentMethodConfig.objects.filter().order_by(
            "display_order", "id"
        )[start:end]
    ]


# ============================================================================
# 2. COMMANDES & CHECKOUT CÔTE D'IVOIRE (TRANSACTION ATOMIQUE)
# ============================================================================

def _execute_atomic_order(
    data: OrderCreateSchema,
    user_id: Optional[int],
    *,
    idempotency_key: Optional[str] = None,
    client_ip: str = "",
) -> Tuple[Order, bool]:
    with transaction.atomic():
        if idempotency_key:
            existing = Order.objects.filter(idempotency_key=idempotency_key).first()
            if existing:
                return existing, False
        pm = PaymentMethodConfig.objects.filter(code=data.payment_method.upper()).first()
        if not pm or not pm.is_active:
            raise HttpError(
                400,
                f"Le moyen de paiement '{data.payment_method}' n'est pas encore activé. Veuillez choisir un moyen opérationnel.",
            )

        subtotal_fcfa = 0
        prepared_items = []

        for req_item in data.items:
            prod_uid = parse_uuid(req_item.product_id, "Pièce introuvable.")
            product = (
                Product.objects.select_for_update()
                .filter(uid=prod_uid, is_active=True)
                .first()
            )
            if not product:
                raise HttpError(400, f"Pièce introuvable ou indisponible.")
            if product.is_out_of_stock_override:
                raise HttpError(400, f"La pièce '{product.name}' est actuellement en rupture de stock.")

            variant = None
            if req_item.variant_id:
                try:
                    var_uid = parse_uuid(req_item.variant_id)
                    variant = (
                        ProductVariant.objects.select_for_update()
                        .filter(uid=var_uid, product_id=product.id)
                        .first()
                    )
                except HttpError:
                    variant = None
            if not variant:
                variant = (
                    ProductVariant.objects.select_for_update()
                    .filter(product_id=product.id, size__iexact=req_item.size)
                    .first()
                )
            if not variant:
                variant = ProductVariant.objects.select_for_update().filter(product_id=product.id).first()

            if not variant or variant.stock < req_item.quantity:
                avail = variant.stock if variant else 0
                raise HttpError(
                    400,
                    f"Stock insuffisant pour '{product.name}' (Taille {req_item.size}). Disponible : {avail}.",
                )

            variant.stock -= req_item.quantity
            variant.save(update_fields=["stock"])

            first_img = (
                ProductImage.objects.select_related("media")
                .filter(product_id=product.id)
                .order_by("display_order")
                .first()
            )
            img_url = first_img.resolved_url if first_img else ""

            line_total = product.price_fcfa * req_item.quantity
            subtotal_fcfa += line_total

            prepared_items.append({
                "product": product,
                "variant": variant,
                "product_name": product.name,
                "product_slug": product.slug,
                "image_url": img_url,
                "size": variant.size,
                "color_name": variant.color_name,
                "unit_price_fcfa": product.price_fcfa,
                "quantity": req_item.quantity,
                "subtotal_fcfa": line_total,
            })

        zone_upper = (data.delivery_zone_type or "ABIDJAN").strip().upper()
        if zone_upper not in {"ABIDJAN", "INTERIEUR", "INTERNATIONAL"}:
            raise HttpError(400, "Zone de livraison invalide (ABIDJAN, INTERIEUR ou INTERNATIONAL).")

        is_cod = pm.code.upper() in {"COD", "CASH_ON_DELIVERY"}
        if is_cod and zone_upper == "INTERNATIONAL":
            raise HttpError(
                400,
                "Le paiement à la livraison est disponible uniquement en Côte d'Ivoire (Abidjan & Intérieur).",
            )

        shipping_fee = _calculate_shipping_fcfa(
            zone_upper, data.city, data.commune, subtotal_fcfa
        )
        discount_fcfa = 0
        applied_promo_code = ""

        if data.promo_code and data.promo_code.strip():
            promo = PromoCode.objects.select_for_update().filter(
                code=data.promo_code.strip().upper(),
                is_active=True,
            ).first()
            if not promo:
                raise HttpError(400, f"Code promo '{data.promo_code}' introuvable ou inactif.")
            if promo.expires_at and promo.expires_at < timezone.now():
                raise HttpError(400, f"Le code promo '{promo.code}' a expiré.")
            if promo.max_uses > 0 and promo.uses_count >= promo.max_uses:
                raise HttpError(400, f"Le code promo '{promo.code}' a atteint sa limite d'utilisation.")
            if promo.assigned_users.exists():
                if not user_id or not promo.assigned_users.filter(id=user_id).exists():
                    raise HttpError(
                        400,
                        f"Le code privilège '{promo.code}' est personnel et réservé au client concerné. Connectez-vous au compte associé pour l'utiliser.",
                    )
            if int(getattr(promo, "max_uses_per_customer", 0) or 0) > 0:
                cust_q = Q()
                if user_id:
                    cust_q |= Q(user_id=user_id)
                clean_email = (data.email or "").strip().lower()
                if clean_email:
                    cust_q |= Q(email__iexact=clean_email)
                if cust_q:
                    used_by_customer = (
                        Order.objects.filter(cust_q, promo_code__iexact=promo.code)
                        .exclude(status=Order.StatusChoices.CANCELLED)
                        .count()
                    )
                    if used_by_customer >= int(promo.max_uses_per_customer):
                        raise HttpError(
                            400,
                            f"Vous avez déjà utilisé le code promo '{promo.code}' (limité à {promo.max_uses_per_customer} utilisation(s) par client).",
                        )
            if subtotal_fcfa < promo.min_order_fcfa:
                raise HttpError(
                    400,
                    f"Montant minimum de {promo.min_order_fcfa:,} FCFA requis pour le code '{promo.code}'.".replace(",", " "),
                )

            if promo.discount_type == PromoCode.DiscountTypeChoices.PERCENT:
                discount_fcfa = int(round(subtotal_fcfa * min(100, promo.discount_value) / 100))
            elif promo.discount_type == PromoCode.DiscountTypeChoices.FIXED:
                discount_fcfa = min(subtotal_fcfa, promo.discount_value)
            elif promo.discount_type == PromoCode.DiscountTypeChoices.FREE_SHIPPING:
                shipping_fee = 0

            applied_promo_code = promo.code
            promo.uses_count += 1
            promo.save(update_fields=["uses_count"])

        total_fcfa = max(0, subtotal_fcfa - discount_fcfa) + shipping_fee

        order = Order.objects.create(
            user_id=user_id,
            email=data.email.lower(),
            full_name=data.full_name,
            phone=data.phone,
            delivery_zone_type=data.delivery_zone_type.upper(),
            city=data.city,
            commune=data.commune,
            address_details=data.address_details,
            landmark=data.landmark,
            latitude=data.latitude,
            longitude=data.longitude,
            payment_method=pm.code,
            payment_reference=data.payment_reference or f"{pm.code}-{uuid.uuid4().hex[:6].upper()}",
            payment_status=Order.PaymentStatusChoices.PENDING,
            status=Order.StatusChoices.PENDING,
            promo_code=applied_promo_code,
            discount_fcfa=discount_fcfa,
            subtotal_fcfa=subtotal_fcfa,
            shipping_fee_fcfa=shipping_fee,
            total_fcfa=total_fcfa,
            idempotency_key=idempotency_key or None,
            cgv_accepted_at=timezone.now(),
            cgv_accepted_ip=client_ip[:64],
            cgv_version=(data.cgv_version or "2026.1").strip()[:32],
            notes=data.notes,
        )

        # Si un Coupon Avoir / Promo couvre 100% de la commande (total == 0 FCFA), validation directe sans passerelle externe
        if total_fcfa == 0 and applied_promo_code:
            order.payment_gateway_ref = f"COUPON-{applied_promo_code}"
            order.payment_checkout_url = ""
            order.payment_status = Order.PaymentStatusChoices.PAID
            order.status = Order.StatusChoices.CONFIRMED
            order.save(
                update_fields=[
                    "payment_gateway_ref",
                    "payment_checkout_url",
                    "payment_status",
                    "status",
                ]
            )
        elif is_cod:
            # Paiement à la livraison (espèces ou Mobile Money au livreur) : pas de passerelle Jèko, commande confirmée, paiement en attente d'encaissement
            order.payment_gateway_ref = f"COD-{order.order_number}"
            order.payment_checkout_url = ""
            order.payment_status = Order.PaymentStatusChoices.PENDING
            order.status = Order.StatusChoices.CONFIRMED
            order.save(
                update_fields=[
                    "payment_gateway_ref",
                    "payment_checkout_url",
                    "payment_status",
                    "status",
                ]
            )
        else:
            # Initialisation passerelle unique Jèko (fail-closed en production ; SANDBOX uniquement si DEBUG=True)
            try:
                gw = init_payment_session(
                    payment_method=pm.code,
                    order_number=order.order_number,
                    amount_fcfa=total_fcfa,
                    customer_name=order.full_name,
                    customer_email=order.email,
                    customer_phone=order.phone,
                )
            except RuntimeError as exc:
                raise HttpError(502, str(exc))

            order.payment_gateway_ref = gw.get("gateway_ref") or ""
            order.payment_checkout_url = gw.get("checkout_url") or ""
            if gw.get("mode") == "SANDBOX" and settings.DEBUG and pm.code.upper() != "COD":
                order.payment_status = Order.PaymentStatusChoices.PAID
                order.status = Order.StatusChoices.CONFIRMED
            order.save(update_fields=["payment_gateway_ref", "payment_checkout_url", "payment_status", "status"])

        for item in prepared_items:
            OrderItem.objects.create(order=order, **item)

        return order, True


@router.post("/orders", response={201: OrderOutSchema})
async def create_order(request, data: OrderCreateSchema):
    if not data.items:
        raise HttpError(400, "Votre sélection est vide.")
    if not data.cgv_accepted:
        raise HttpError(400, "Vous devez accepter les Conditions Générales de Vente (CGV) pour commander.")

    xff = (request.META.get("HTTP_X_FORWARDED_FOR") or "").strip()
    client_ip = xff.split(",")[0].strip()[:64] if xff else (request.META.get("REMOTE_ADDR") or "")[:64]

    turnstile_tok = request.headers.get("X-Turnstile-Token", "")
    if not verify_turnstile_token(turnstile_tok, client_ip):
        raise HttpError(400, "Vérification anti-bot Cloudflare Turnstile requise.")

    raw_idem = (request.headers.get("Idempotency-Key") or data.idempotency_key or "").strip()[:120]
    idem_key = raw_idem if len(raw_idem) >= 8 else None

    caller_user = await optional_authenticate_request(request)
    user_id = caller_user.id if caller_user else None

    order, created = await sync_to_async(_execute_atomic_order, thread_sensitive=True)(
        data, user_id, idempotency_key=idem_key, client_ip=client_ip
    )
    if not created:
        return 201, await _serialize_order(order)

    await create_notification(
        audience="ADMIN",
        required_permission="orders.view",
        category="ORDER",
        title=f"Nouvelle commande #{order.order_number}",
        message=f"{order.full_name} — {order.total_fcfa:,} FCFA ({order.commune}, {order.city}).".replace(",", " "),
        link="/obsidian-atelier-x9k/orders",
    )
    if user_id:
        await create_notification(
            audience="CLIENT",
            recipient_id=user_id,
            category="ORDER",
            title=f"Commande #{order.order_number} confirmée",
            message=f"Votre commande de {order.total_fcfa:,} FCFA est confirmée et en préparation à Abidjan.".replace(",", " "),
            link="/account?section=orders",
        )

    # Envoi automatique de l'e-mail de confirmation client + alerte équipe via Brevo SMTP
    site_url = resolve_public_site_url(request)
    order_items_list = [it async for it in OrderItem.objects.filter(order_id=order.id).order_by("id")]
    c_subj, c_html = render_order_confirmation_email(order, order_items_list, site_url)
    fire_and_forget_email(to=order.email, subject=c_subj, html_body=c_html)
    company_cfg = await sync_to_async(CompanySettings.get_solo)()
    team_emails = [
        e.strip()
        for e in (company_cfg.form_recipient_email or os.getenv("ESTLE_TEAM_EMAIL", "estlecotedivoire@gmail.com")).split(",")
        if e.strip()
    ]
    send_or_defer_email(
        to=team_emails,
        subject=f"[NOUVELLE COMMANDE] #{order.order_number} — {order.full_name}",
        html_body=c_html,
        reply_to=order.email,
        category="TEAM_ORDER",
    )
    return 201, await _serialize_order(order)


@router.get("/orders/my", response=List[OrderOutSchema], auth=AsyncAuthBearer())
async def list_my_orders(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    start, end = _clamp_pagination(limit, offset)
    user = request.auth
    orders = []
    async for o in (
        Order.objects.filter(Q(user_id=user.id) | Q(email__iexact=user.email))
        .prefetch_related("items__product", "items__variant")
        .order_by("-created_at")[start:end]
    ):
        orders.append(await _serialize_order(o))
    return orders


@router.post("/orders/track", response=OrderOutSchema)
async def track_order_public(request, data: OrderTrackInSchema):
    num = data.order_number.strip().upper()
    contact = data.contact.strip().lower()
    order = await Order.objects.filter(order_number__iexact=num).afirst()
    if not order:
        raise HttpError(404, "Aucune commande trouvée avec ce numéro.")
    clean_phone = "".join(ch for ch in order.phone if ch.isdigit())
    clean_contact = "".join(ch for ch in contact if ch.isdigit())
    email_match = order.email.lower() == contact
    phone_match = bool(clean_contact and len(clean_contact) >= 6 and clean_contact in clean_phone)
    if not (email_match or phone_match):
        raise HttpError(403, "L'adresse e-mail ou le numéro de téléphone ne correspond pas à cette commande.")
    return await _serialize_order(order)


def _mask_email(email: str) -> str:
    if "@" not in (email or ""):
        return "***"
    local, domain = email.split("@", 1)
    prefix = local[:2] if len(local) > 2 else local[:1]
    return f"{prefix}***@{domain}"


def _mask_phone(phone: str) -> str:
    digits = "".join(ch for ch in (phone or "") if ch.isdigit())
    if len(digits) < 4:
        return "***"
    return f"***{digits[-4:]}"


@router.get("/orders/{order_number}", response=OrderOutSchema)
async def get_order_by_number(request, order_number: str):
    try:
        order = await Order.objects.aget(order_number=order_number)
    except Order.DoesNotExist:
        raise HttpError(404, "Commande introuvable.")

    # Vérifier si l'appelant est le propriétaire authentifié ou un administrateur (Bearer ou cookie + sec_fp)
    is_owner_or_admin = False
    caller = await optional_authenticate_request(request)
    if caller and (
        caller.is_staff
        or caller.is_superuser
        or order.user_id == caller.id
        or caller.email.lower() == order.email.lower()
    ):
        is_owner_or_admin = True

    serialized = await _serialize_order(order)
    if not is_owner_or_admin:
        # Masquer TOUTES les données personnelles sensibles pour tout visiteur non authentifié
        serialized["email"] = _mask_email(serialized.get("email", ""))
        serialized["phone"] = _mask_phone(serialized.get("phone", ""))
        serialized["full_name"] = "Client ETSLE"
        serialized["address_details"] = "Adresse protégée"
        serialized["landmark"] = ""
        serialized["latitude"] = None
        serialized["longitude"] = None
        serialized["notes"] = ""
    return serialized


# ============================================================================
# 3. ESPACE ADMINISTRATEUR SÉCURISÉ JWT (/api/v1/v-ctrl-x9k/...)
# ============================================================================

@router.get("/v-ctrl-x9k/products", response=List[ProductSchema], auth=AsyncAdminAuthBearer())
async def admin_list_products(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    require_permission(request.auth, "products.manage")
    start, end = _clamp_pagination(limit, offset)
    products = [
        p
        async for p in Product.objects.filter()
        .select_related("collection", "subcategory")
        .prefetch_related("images__media", "variants")
        .order_by("-created_at")[start:end]
    ]
    rating_map = await _get_rating_stats_map([p.id for p in products])
    out = []
    for p in products:
        out.append(await _serialize_product(p, rating_map=rating_map))
    return out


async def _resolve_product_image_input(
    img: AdminImageInputSchema,
) -> Tuple[Optional[Media], str]:
    """
    Résout une entrée image produit vers un Media R2 (stocké uniquement via FK, jamais d'URL complète en BDD)
    ou vers une URL externe historique (ex: Unsplash) si non gérée par la médiathèque.
    """
    if img.media_id:
        try:
            m_uid = parse_uuid(img.media_id, "Média introuvable.")
            media_obj = await Media.objects.filter(uid=m_uid).afirst()
            if media_obj:
                return media_obj, ""
        except HttpError:
            pass

    raw_url = (img.image_url or "").strip()
    if not raw_url:
        return None, ""

    candidate_rel = raw_url.lstrip("/")
    r2_public = getattr(settings, "R2_PUBLIC_URL", "").strip().rstrip("/")
    if r2_public and raw_url.startswith(r2_public + "/"):
        candidate_rel = raw_url[len(r2_public) + 1 :].lstrip("/")
    elif "/media/" in raw_url and raw_url.startswith(("http://127.0.0.1", "http://localhost")):
        candidate_rel = raw_url.split("/media/", 1)[1].lstrip("/")

    if candidate_rel and not candidate_rel.startswith(("http://", "https://")):
        media_obj = await Media.objects.filter(chemin_relatif=candidate_rel).afirst()
        if media_obj:
            return media_obj, ""
        return None, candidate_rel

    return None, raw_url


@router.get("/v-ctrl-x9k/subcategories", response=List[ProductSubCategorySchema], auth=AsyncAdminAuthBearer())
async def admin_list_subcategories(
    request,
    universe: Optional[str] = None,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    require_permission(request.auth, "products.manage")
    start, end = _clamp_pagination(limit, offset)
    qs = ProductSubCategory.objects.all()
    if universe and universe.upper() != "ALL":
        qs = qs.filter(universe=universe.upper())
    items = [s async for s in qs.order_by("universe", "display_order", "name")[start:end]]
    counts: Dict[int, int] = {}
    if items:
        sub_ids = [s.id for s in items]
        async for row in (
            Product.objects.filter(subcategory_id__in=sub_ids)
            .values("subcategory_id")
            .annotate(cnt=Count("id"))
        ):
            counts[row["subcategory_id"]] = row["cnt"]
    return [
        {
            "id": str(s.uid),
            "universe": s.universe,
            "name": s.name,
            "slug": s.slug,
            "display_order": s.display_order,
            "is_active": s.is_active,
            "product_count": counts.get(s.id, 0),
        }
        for s in items
    ]


@router.post("/v-ctrl-x9k/subcategories", response={201: ProductSubCategorySchema}, auth=AsyncAdminAuthBearer())
async def admin_create_subcategory(request, data: AdminSubCategoryWriteSchema):
    require_permission(request.auth, "products.manage")
    universe = (data.universe or "CLOTHING").strip().upper()
    if universe not in ("CLOTHING", "FOOTWEAR", "ACCESSORIES"):
        raise HttpError(400, "Univers produit invalide (CLOTHING, FOOTWEAR ou ACCESSORIES).")
    clean_name = data.name.strip()
    base_slug = slugify(data.slug or clean_name) or f"cat-{uuid.uuid4().hex[:6]}"
    slug = base_slug
    if await ProductSubCategory.objects.filter(universe=universe, slug=slug).aexists():
        slug = f"{base_slug}-{uuid.uuid4().hex[:4]}"
    obj = await ProductSubCategory.objects.acreate(
        universe=universe,
        name=clean_name,
        slug=slug,
        display_order=data.display_order,
        is_active=data.is_active,
    )
    await record_audit(
        request.auth,
        "SUBCATEGORY_CREATED",
        "ProductSubCategory",
        str(obj.uid),
        f"Sous-catégorie [{obj.universe}] {obj.name} créée",
    )
    return 201, {
        "id": str(obj.uid),
        "universe": obj.universe,
        "name": obj.name,
        "slug": obj.slug,
        "display_order": obj.display_order,
        "is_active": obj.is_active,
        "product_count": 0,
    }


@router.put("/v-ctrl-x9k/subcategories/{sub_id}", response=ProductSubCategorySchema, auth=AsyncAdminAuthBearer())
async def admin_update_subcategory(request, sub_id: str, data: AdminSubCategoryWriteSchema):
    require_permission(request.auth, "products.manage")
    sub_uid = parse_uuid(sub_id, "Sous-catégorie introuvable.")
    obj = await ProductSubCategory.objects.filter(uid=sub_uid).afirst()
    if not obj:
        raise HttpError(404, "Sous-catégorie introuvable.")
    universe = (data.universe or obj.universe).strip().upper()
    if universe not in ("CLOTHING", "FOOTWEAR", "ACCESSORIES"):
        raise HttpError(400, "Univers produit invalide.")
    clean_name = data.name.strip()
    new_slug = slugify(data.slug or clean_name) or obj.slug
    if (
        await ProductSubCategory.objects.filter(universe=universe, slug=new_slug)
        .exclude(id=obj.id)
        .aexists()
    ):
        new_slug = f"{new_slug}-{uuid.uuid4().hex[:4]}"
    obj.universe = universe
    obj.name = clean_name
    obj.slug = new_slug
    obj.display_order = data.display_order
    obj.is_active = data.is_active
    await obj.asave()
    await record_audit(
        request.auth,
        "SUBCATEGORY_UPDATED",
        "ProductSubCategory",
        str(obj.uid),
        f"Sous-catégorie [{obj.universe}] {obj.name} mise à jour",
    )
    cnt = await Product.objects.filter(subcategory_id=obj.id).acount()
    return {
        "id": str(obj.uid),
        "universe": obj.universe,
        "name": obj.name,
        "slug": obj.slug,
        "display_order": obj.display_order,
        "is_active": obj.is_active,
        "product_count": cnt,
    }


@router.delete("/v-ctrl-x9k/subcategories/{sub_id}", auth=AsyncAdminAuthBearer())
async def admin_delete_subcategory(request, sub_id: str):
    require_permission(request.auth, "products.manage")
    sub_uid = parse_uuid(sub_id, "Sous-catégorie introuvable.")
    obj = await ProductSubCategory.objects.filter(uid=sub_uid).afirst()
    if not obj:
        raise HttpError(404, "Sous-catégorie introuvable.")
    detached = await Product.objects.filter(subcategory_id=obj.id).acount()
    sub_label = f"[{obj.universe}] {obj.name}"
    sub_uid_str = str(obj.uid)
    await obj.adelete()
    await record_audit(
        request.auth,
        "SUBCATEGORY_DELETED",
        "ProductSubCategory",
        sub_uid_str,
        f"Sous-catégorie {sub_label} supprimée ({detached} produit(s) détaché(s))",
    )
    return {"deleted": True, "detached_products": detached}


@router.post("/v-ctrl-x9k/products", response={201: ProductSchema}, auth=AsyncAdminAuthBearer())
async def admin_create_product(request, data: AdminProductWriteSchema):
    require_permission(request.auth, "products.manage")
    col_uid = parse_uuid(data.collection_id, "Collection introuvable.")
    col = await Collection.objects.filter(uid=col_uid).afirst()
    if not col:
        raise HttpError(400, "Collection introuvable.")

    category_key = _collection_category_key(col)
    expected_universe = _product_universe_for_category(category_key)
    sub_obj = None
    if data.subcategory_id:
        sub_uid = parse_uuid(data.subcategory_id, "Sous-catégorie introuvable.")
        sub_obj = await ProductSubCategory.objects.filter(uid=sub_uid).afirst()
        if not sub_obj:
            raise HttpError(400, "Sous-catégorie introuvable.")
        if sub_obj.universe != expected_universe:
            raise HttpError(400, "La sous-catégorie ne correspond pas à l'univers du produit.")

    slug = data.slug or slugify(data.name)
    if await Product.objects.filter(slug=slug).aexists():
        slug = f"{slug}-{uuid.uuid4().hex[:4]}"

    sku = data.sku or f"ETSLE-{uuid.uuid4().hex[:6].upper()}"
    p = await Product.objects.acreate(
        collection=col,
        category=category_key,
        subcategory=sub_obj,
        name=data.name,
        slug=slug,
        sku=sku,
        price_fcfa=data.price_fcfa,
        compare_at_price_fcfa=data.compare_at_price_fcfa,
        short_description=data.short_description,
        description=data.description,
        fabric_specs=data.fabric_specs,
        cut_specs=data.cut_specs,
        care_instructions=data.care_instructions,
        shader_preset=data.shader_preset,
        is_new_arrival=data.is_new_arrival,
        is_featured=data.is_featured,
        is_out_of_stock_override=data.is_out_of_stock_override,
        is_active=data.is_active,
    )

    for idx, img in enumerate(data.images):
        media_obj, fallback_url = await _resolve_product_image_input(img)
        if not media_obj and not fallback_url:
            continue
        await ProductImage.objects.acreate(
            product=p,
            media=media_obj,
            image_url="" if media_obj else fallback_url,
            view_type=img.view_type,
            caption=img.caption,
            display_order=img.display_order or idx,
        )

    if data.variants:
        for v in data.variants:
            await ProductVariant.objects.acreate(
                product=p,
                size=v.size,
                color_name=v.color_name,
                color_hex=v.color_hex,
                stock=v.stock,
                sku_variant=f"{sku}-{v.size}-{uuid.uuid4().hex[:3].upper()}",
            )
    else:
        default_sizes = (
            ["UNIQUE"]
            if category_key == "ACCESSORIES"
            else ["EU 40", "EU 41", "EU 42", "EU 43", "EU 44"]
            if category_key == "FOOTWEAR"
            else ["S", "M", "L", "XL"]
        )
        for sz in default_sizes:
            await ProductVariant.objects.acreate(
                product=p,
                size=sz,
                color_name="Obsidian Black",
                color_hex="#080808",
                stock=8,
                sku_variant=f"{sku}-{sz.replace(' ', '')}",
            )

    p_full = await Product.objects.select_related("collection", "subcategory").aget(id=p.id)
    await record_audit(
        request.auth,
        "PRODUCT_CREATED",
        f"Création pièce {p_full.name} ({p_full.sku}) — {p_full.price_fcfa} FCFA",
        "Product",
        str(p_full.uid),
    )
    return 201, await _serialize_product(p_full)


@router.put("/v-ctrl-x9k/products/{product_id}", response=ProductSchema, auth=AsyncAdminAuthBearer())
async def admin_update_product(request, product_id: str, data: AdminProductWriteSchema):
    require_permission(request.auth, "products.manage")
    prod_uid = parse_uuid(product_id, "Produit introuvable.")
    try:
        p = await Product.objects.aget(uid=prod_uid)
    except Product.DoesNotExist:
        raise HttpError(404, "Produit introuvable.")

    col_uid = parse_uuid(data.collection_id, "Collection introuvable.")
    col = await Collection.objects.filter(uid=col_uid).afirst()
    if not col:
        raise HttpError(400, "Collection introuvable.")

    category_key = _collection_category_key(col)
    expected_universe = _product_universe_for_category(category_key)
    sub_obj = None
    if data.subcategory_id:
        sub_uid = parse_uuid(data.subcategory_id, "Sous-catégorie introuvable.")
        sub_obj = await ProductSubCategory.objects.filter(uid=sub_uid).afirst()
        if not sub_obj:
            raise HttpError(400, "Sous-catégorie introuvable.")
        if sub_obj.universe != expected_universe:
            raise HttpError(400, "La sous-catégorie ne correspond pas à l'univers du produit.")

    p.collection = col
    p.category = category_key
    p.subcategory = sub_obj
    p.name = data.name
    p.price_fcfa = data.price_fcfa
    p.compare_at_price_fcfa = data.compare_at_price_fcfa
    p.short_description = data.short_description
    p.description = data.description
    p.fabric_specs = data.fabric_specs
    p.cut_specs = data.cut_specs
    p.care_instructions = data.care_instructions
    p.shader_preset = data.shader_preset
    p.is_new_arrival = data.is_new_arrival
    p.is_featured = data.is_featured
    p.is_out_of_stock_override = data.is_out_of_stock_override
    p.is_active = data.is_active
    await p.asave()

    if data.images:
        await ProductImage.objects.filter(product_id=p.id).adelete()
        for idx, img in enumerate(data.images):
            media_obj, fallback_url = await _resolve_product_image_input(img)
            if not media_obj and not fallback_url:
                continue
            await ProductImage.objects.acreate(
                product=p,
                media=media_obj,
                image_url="" if media_obj else fallback_url,
                view_type=img.view_type,
                caption=img.caption,
                display_order=img.display_order or idx,
            )

    if data.variants:
        await ProductVariant.objects.filter(product_id=p.id).adelete()
        for v in data.variants:
            await ProductVariant.objects.acreate(
                product=p,
                size=v.size,
                color_name=v.color_name,
                color_hex=v.color_hex,
                stock=v.stock,
                sku_variant=f"{p.sku}-{v.size}-{uuid.uuid4().hex[:3].upper()}",
            )

    p_full = await Product.objects.select_related("collection", "subcategory").aget(id=p.id)
    return await _serialize_product(p_full)


@router.post("/v-ctrl-x9k/products/{product_id}/toggle-stock", response=ProductSchema, auth=AsyncAdminAuthBearer())
async def admin_toggle_product_out_of_stock(request, product_id: str):
    require_permission(request.auth, "products.manage")
    prod_uid = parse_uuid(product_id, "Produit introuvable.")
    try:
        p = await Product.objects.select_related("collection").aget(uid=prod_uid)
    except Product.DoesNotExist:
        raise HttpError(404, "Produit introuvable.")

    p.is_out_of_stock_override = not p.is_out_of_stock_override
    await p.asave(update_fields=["is_out_of_stock_override"])
    return await _serialize_product(p)


def _trigger_stock_alerts_sync(
    product_id: int,
    product_name: str,
    product_slug: str,
    size: str,
    new_stock: int = 1,
    max_cap: int = 30,
) -> int:
    """
    Notifie par e-mail les clients en liste d'attente StockAlert lorsqu'une variante repasse en stock (0 -> >0).
    Plafond intelligent FIFO (premier inscrit, premier servi) : min(new_stock * 3, max_cap)
    pour protéger le quota Brevo et éviter de notifier plus de clients que le stock disponible.
    """
    limit = min(max(1, int(new_stock or 1)) * 3, max(1, int(max_cap)))
    pending = list(
        StockAlert.objects.filter(product_id=product_id, notified=False)
        .filter(Q(size="") | Q(size__iexact=size))
        .order_by("created_at", "id")[:limit]
    )
    if not pending:
        return 0
    site_url = resolve_public_site_url()
    product_url = f"{site_url}/product/{product_slug}"
    subject, html_body = render_back_in_stock_email(product_name, product_url, size=size)
    sent_count = 0
    for alert in pending:
        res = send_brevo_email_sync(
            to=alert.email,
            subject=subject,
            html_body=html_body,
            queue_on_failure=False,
            category="STOCK_ALERT",
        )
        if res.get("delivered"):
            StockAlert.objects.filter(id=alert.id).update(notified=True)
            sent_count += 1
        else:
            # Quota Brevo atteint ou erreur SMTP : on stoppe immédiatement pour garder les clients restants en attente
            break
    return sent_count


@router.patch("/v-ctrl-x9k/variants/{variant_id}/stock", response=dict, auth=AsyncAdminAuthBearer())
async def admin_update_variant_stock(request, variant_id: str, data: AdminVariantStockPatchSchema):
    require_permission(request.auth, "products.manage")
    var_uid = parse_uuid(variant_id, "Variante introuvable.")

    def _update_single():
        with transaction.atomic():
            v = (
                ProductVariant.objects.select_for_update()
                .select_related("product")
                .filter(uid=var_uid)
                .first()
            )
            if not v:
                raise HttpError(404, "Variante introuvable.")
            prev_stock = int(v.stock)
            v.stock = data.stock
            v.save(update_fields=["stock"])
            notified_count = 0
            if prev_stock == 0 and v.stock > 0 and data.notify_alerts:
                notified_count = _trigger_stock_alerts_sync(
                    v.product_id, v.product.name, v.product.slug, v.size, new_stock=v.stock
                )
            return v, prev_stock, notified_count

    v, prev_stock, notified_count = await sync_to_async(_update_single, thread_sensitive=True)()
    reason_txt = (data.reason or "").strip()
    await record_audit(
        request.auth,
        "STOCK_ADJUSTED",
        f"Stock {v.product.name} ({v.size} / {v.color_name}) : {prev_stock} → {v.stock}"
        + (f" | Motif : {reason_txt}" if reason_txt else "")
        + (f" | {notified_count} alerte(s) client notifiée(s)" if notified_count else ""),
        "ProductVariant",
        str(v.uid),
        metadata={"before": {"stock": prev_stock}, "after": {"stock": v.stock}},
    )
    return {
        "id": str(v.uid),
        "stock": v.stock,
        "prev_stock": prev_stock,
        "size": v.size,
        "color_name": v.color_name,
        "notified_alerts_count": notified_count,
    }


@router.post("/v-ctrl-x9k/inventory/bulk-restock", response=dict, auth=AsyncAdminAuthBearer())
async def admin_bulk_restock(request, data: AdminBulkRestockSchema):
    """Réapprovisionnement / ajustement de stock atomique par lot avec audit et notifications StockAlert auto."""
    require_permission(request.auth, "products.manage")
    parsed_uids = [parse_uuid(vid, "Identifiant de variante invalide.") for vid in data.variant_ids]

    def _bulk_sync():
        with transaction.atomic():
            variants = list(
                ProductVariant.objects.select_for_update()
                .select_related("product")
                .filter(uid__in=parsed_uids)
                .order_by("id")
            )
            if not variants:
                raise HttpError(404, "Aucune variante trouvée pour ce réapprovisionnement.")
            total_delta = 0
            notified_total = 0
            restocked_labels: list[str] = []
            for v in variants:
                prev_stock = int(v.stock)
                if data.mode == "SET":
                    next_stock = max(0, int(data.quantity))
                else:
                    next_stock = max(0, prev_stock + int(data.quantity))
                if next_stock != prev_stock:
                    v.stock = next_stock
                    v.save(update_fields=["stock"])
                    total_delta += next_stock - prev_stock
                    restocked_labels.append(f"{v.product.name} ({v.size}): {prev_stock}→{next_stock}")
                    if prev_stock == 0 and next_stock > 0 and data.notify_alerts:
                        notified_total += _trigger_stock_alerts_sync(
                            v.product_id, v.product.name, v.product.slug, v.size, new_stock=next_stock
                        )
            return len(variants), total_delta, notified_total, restocked_labels

    updated_count, total_delta, notified_total, labels = await sync_to_async(
        _bulk_sync, thread_sensitive=True
    )()
    reason_clean = (data.reason or "Réapprovisionnement atelier").strip()
    sign = "+" if total_delta >= 0 else ""
    preview = ", ".join(labels[:5]) + ("..." if len(labels) > 5 else "")
    await record_audit(
        request.auth,
        "STOCK_BULK_RESTOCK",
        f"Réapprovisionnement lot ({updated_count} variante(s), {sign}{total_delta} unité(s)) — Motif : {reason_clean}"
        + (f" | {preview}" if preview else "")
        + (f" | {notified_total} client(s) StockAlert notifié(s)" if notified_total else ""),
        "ProductVariant",
        "BULK",
    )
    return {
        "updated_count": updated_count,
        "total_units_delta": total_delta,
        "notified_alerts_count": notified_total,
        "reason": reason_clean,
    }


@router.delete("/v-ctrl-x9k/products/{product_id}", response=dict, auth=AsyncAdminAuthBearer())
async def admin_delete_product(request, product_id: str):
    require_permission(request.auth, "products.manage")
    prod_uid = parse_uuid(product_id, "Produit introuvable.")
    p = await Product.objects.filter(uid=prod_uid).afirst()
    if not p:
        raise HttpError(404, "Produit introuvable.")

    if await OrderItem.objects.filter(product_id=p.id).aexists():
        p.is_active = False
        await p.asave(update_fields=["is_active"])
        return {
            "deleted": False,
            "archived": True,
            "id": str(prod_uid),
            "message": "Article lié à des commandes existantes : désactivé du catalogue pour préserver l'historique.",
        }

    # Récupérer les médias R2 liés avant suppression du produit
    linked_media_ids = [
        mid
        async for mid in ProductImage.objects.filter(
            product_id=p.id, media_id__isnull=False
        ).values_list("media_id", flat=True)
    ]

    await p.adelete()

    # Supprimer sur Cloudflare R2 les images qui ne sont plus utilisées ailleurs
    cleaned_r2_keys: List[str] = []
    for mid in set(linked_media_ids):
        still_used = await ProductImage.objects.filter(media_id=mid).aexists()
        if not still_used:
            media_obj = await Media.objects.filter(id=mid).afirst()
            if media_obj:
                rel_key = media_obj.chemin_relatif
                await sync_to_async(delete_from_r2)(rel_key)
                await media_obj.adelete()
                cleaned_r2_keys.append(rel_key)

    await record_audit(
        request.auth,
        "PRODUCT_DELETED",
        f"Produit supprimé : {p.name} ({p.sku})",
        "Product",
        str(prod_uid),
    )

    return {
        "deleted": True,
        "archived": False,
        "id": str(prod_uid),
        "cleaned_media": cleaned_r2_keys,
    }


PROTECTED_COLLECTION_SLUGS = {"streetwear", "gothique"}


@router.get("/v-ctrl-x9k/collections", response=List[CollectionSchema], auth=AsyncAdminAuthBearer())
async def admin_list_collections(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    require_permission(request.auth, "collections.manage")
    start, end = _clamp_pagination(limit, offset)
    out = []
    async for c in (
        Collection.objects.annotate(
            annotated_product_count=Count("products", distinct=True),
            annotated_look_count=Count("looks", distinct=True),
        )
        .order_by("showcase_index", "id")[start:end]
    ):
        out.append(await _serialize_collection(c))
    return out


@router.post("/v-ctrl-x9k/collections", response={201: CollectionSchema}, auth=AsyncAdminAuthBearer())
async def admin_create_collection(request, data: AdminCollectionWriteSchema):
    require_permission(request.auth, "collections.manage")
    slug = data.slug or slugify(data.name)
    if await Collection.objects.filter(slug=slug).aexists():
        slug = f"{slug}-{uuid.uuid4().hex[:4]}"

    preset = data.theme_preset.upper() if data.theme_preset else "LIGHT"
    if preset not in ("LIGHT", "STREETWEAR", "GOTHIC"):
        preset = "LIGHT"

    c = await Collection.objects.acreate(
        code=data.code,
        name=data.name,
        slug=slug,
        subtitle=data.subtitle,
        description=data.description,
        editorial_quote=data.editorial_quote,
        hero_image=data.hero_image,
        secondary_image=data.secondary_image,
        theme_preset=preset,
        accent_color=data.accent_color,
        showcase_index=data.showcase_index,
        shader_type=data.shader_type,
        hero_model_url=(data.hero_model_url or "/models/estle-samurai.glb").strip(),
        show_in_hero=data.show_in_hero,
        is_featured=data.is_featured,
        is_active=data.is_active,
    )
    await record_audit(
        request.auth,
        "COLLECTION_CREATED",
        "Collection",
        str(c.uid),
        f"Création collection {c.name} ({c.theme_preset})",
    )
    return 201, await _serialize_collection(c)


@router.put("/v-ctrl-x9k/collections/{collection_id}", response=CollectionSchema, auth=AsyncAdminAuthBearer())
async def admin_update_collection(request, collection_id: str, data: AdminCollectionWriteSchema):
    require_permission(request.auth, "collections.manage")
    col_uid = parse_uuid(collection_id, "Collection introuvable.")
    try:
        c = await Collection.objects.aget(uid=col_uid)
    except Collection.DoesNotExist:
        raise HttpError(404, "Collection introuvable.")

    preset = data.theme_preset.upper() if data.theme_preset else "LIGHT"
    if preset not in ("LIGHT", "STREETWEAR", "GOTHIC"):
        preset = "LIGHT"

    is_protected = c.slug in PROTECTED_COLLECTION_SLUGS

    prev_slug = c.slug
    prev_model_url = (c.hero_model_url or "").strip()
    c.code = data.code
    c.name = data.name
    if not is_protected and data.slug and data.slug != c.slug:
        candidate = slugify(data.slug)
        if candidate and not await Collection.objects.filter(slug=candidate).exclude(id=c.id).aexists():
            c.slug = candidate
    c.subtitle = data.subtitle
    c.description = data.description
    c.editorial_quote = data.editorial_quote
    c.hero_image = data.hero_image
    c.secondary_image = data.secondary_image
    c.theme_preset = preset
    c.accent_color = data.accent_color
    c.showcase_index = data.showcase_index
    c.shader_type = data.shader_type
    c.hero_model_url = (data.hero_model_url or DEFAULT_HERO_GLB_URL).strip()
    c.show_in_hero = data.show_in_hero
    c.is_featured = data.is_featured
    c.is_active = True if is_protected else data.is_active
    await c.asave()
    if prev_model_url and prev_model_url != c.hero_model_url:
        await _cleanup_unused_custom_glb(prev_model_url)
    if c.slug != prev_slug:
        await Product.objects.filter(collection_id=c.id).aupdate(
            category=_collection_category_key(c)
        )
    await record_audit(
        request.auth,
        "COLLECTION_UPDATED",
        "Collection",
        str(c.uid),
        f"Modification collection {c.name} ({c.theme_preset})",
    )

    return await _serialize_collection(c)


@router.delete("/v-ctrl-x9k/collections/{collection_id}", response=dict, auth=AsyncAdminAuthBearer())
async def admin_delete_collection(request, collection_id: str):
    require_permission(request.auth, "collections.manage")
    col_uid = parse_uuid(collection_id, "Collection introuvable.")

    @sync_to_async
    def _delete():
        with transaction.atomic():
            col = Collection.objects.filter(uid=col_uid).first()
            if not col:
                raise HttpError(404, "Collection introuvable.")
            if col.slug in PROTECTED_COLLECTION_SLUGS:
                raise HttpError(
                    403,
                    f"La collection par défaut '{col.name}' est protégée et ne peut jamais être supprimée.",
                )
            Look.objects.filter(collection_id=col.id).update(collection=None)
            fallback = (
                Collection.objects.exclude(id=col.id)
                .filter(is_active=True)
                .order_by("showcase_index", "id")
                .first()
                or Collection.objects.exclude(id=col.id).order_by("showcase_index", "id").first()
            )
            prod_count = Product.objects.filter(collection_id=col.id).count()
            if prod_count > 0:
                if not fallback:
                    raise HttpError(
                        400,
                        "Impossible de supprimer la dernière collection contenant des articles.",
                    )
                fallback_cat = _collection_category_key(fallback)
                Product.objects.filter(collection_id=col.id).update(
                    collection=fallback,
                    category=fallback_cat,
                )
            col_name = col.name
            old_model_url = (col.hero_model_url or "").strip()
            col.delete()
            msg = (
                f"Collection '{col_name}' supprimée ({prod_count} article(s) transféré(s) vers '{fallback.name}')."
                if prod_count > 0 and fallback
                else f"Collection '{col_name}' supprimée."
            )
            return {
                "deleted": True,
                "id": str(col_uid),
                "message": msg,
                "col_name": col_name,
                "old_model_url": old_model_url,
            }

    res = await _delete()
    if res.get("old_model_url"):
        await _cleanup_unused_custom_glb(res["old_model_url"])
    await record_audit(
        request.auth,
        "COLLECTION_DELETED",
        "Collection",
        str(col_uid),
        f"Suppression collection {res['col_name']}",
    )
    return {"deleted": res["deleted"], "id": res["id"], "message": res["message"]}


@router.get("/v-ctrl-x9k/orders", response=List[OrderOutSchema], auth=AsyncAdminAuthBearer())
async def admin_list_orders(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    if not (request.auth.has_estle_perm("orders.view") or request.auth.has_estle_perm("orders.manage")):
        raise HttpError(403, "Permission 'orders.view' requise.")
    start, end = _clamp_pagination(limit, offset)
    out = []
    async for o in (
        Order.objects.filter()
        .select_related("user")
        .prefetch_related("items__product", "items__variant")
        .order_by("-created_at")[start:end]
    ):
        out.append(await _serialize_order(o))
    return out


@router.patch("/v-ctrl-x9k/orders/{order_id}/status", response=OrderOutSchema, auth=AsyncAdminAuthBearer())
async def admin_update_order_status(request, order_id: str, data: AdminOrderStatusPatchSchema):
    require_permission(request.auth, "orders.manage")
    ord_uid = parse_uuid(order_id, "Commande introuvable.")

    if data.tracking_url is not None:
        clean_turl_check = data.tracking_url.strip()[:500]
        if clean_turl_check and not (
            clean_turl_check.startswith("https://") or clean_turl_check.startswith("http://")
        ):
            raise HttpError(400, "L'URL de suivi doit commencer par https:// ou http://.")

    def _update_order_atomic():
        restored_units = 0
        notified_alerts = 0
        with transaction.atomic():
            o = Order.objects.select_for_update().filter(uid=ord_uid).first()
            if not o:
                raise HttpError(404, "Commande introuvable.")

            prev_status = o.status
            prev_tracking = o.tracking_number or ""
            o.status = data.status
            if data.payment_status:
                o.payment_status = data.payment_status
            if data.carrier_name is not None:
                o.carrier_name = data.carrier_name.strip()[:120]
            if data.tracking_number is not None:
                o.tracking_number = data.tracking_number.strip()[:120]
            if data.tracking_url is not None:
                o.tracking_url = data.tracking_url.strip()[:500]

            if data.status == Order.StatusChoices.DELIVERED:
                if not o.delivered_at:
                    o.delivered_at = timezone.now()
                if (
                    o.payment_method.upper() in {"COD", "CASH_ON_DELIVERY"}
                    and o.payment_status == Order.PaymentStatusChoices.PENDING
                ):
                    o.payment_status = Order.PaymentStatusChoices.PAID

            # Restauration atomique du stock (1 seule fois) lorsqu'une commande passe à CANCELLED
            if (
                prev_status != Order.StatusChoices.CANCELLED
                and data.status == Order.StatusChoices.CANCELLED
            ):
                items = list(
                    OrderItem.objects.filter(order_id=o.id, variant_id__isnull=False)
                )
                variant_ids = [it.variant_id for it in items if it.variant_id]
                variants_map = {
                    v.id: v
                    for v in ProductVariant.objects.select_for_update()
                    .select_related("product")
                    .filter(id__in=variant_ids)
                }
                for it in items:
                    v = variants_map.get(it.variant_id)
                    if not v:
                        continue
                    prev_s = int(v.stock)
                    qty = max(1, int(it.quantity or 1))
                    v.stock = prev_s + qty
                    v.save(update_fields=["stock"])
                    restored_units += qty
                    if prev_s == 0 and v.stock > 0:
                        notified_alerts += _trigger_stock_alerts_sync(
                            v.product_id, v.product.name, v.product.slug, v.size, new_stock=v.stock
                        )

            o.save()
            return o, prev_status, prev_tracking, restored_units, notified_alerts

    o, prev_status, prev_tracking, restored_units, notified_alerts = await sync_to_async(
        _update_order_atomic, thread_sensitive=True
    )()
    if restored_units > 0:
        await record_audit(
            request.auth,
            "ORDER_CANCELLED_RESTOCK",
            f"Commande #{o.order_number} annulée → {restored_units} unité(s) restaurée(s) en stock"
            + (f" | {notified_alerts} alerte(s) client notifiée(s)" if notified_alerts else ""),
            "Order",
            str(o.uid),
        )

    if o.user_id and (prev_status != data.status or (o.tracking_number and o.tracking_number != prev_tracking)):
        status_messages = {
            "CONFIRMED": ("Commande confirmée", f"Votre commande #{o.order_number} est confirmée par l'atelier ETSLE."),
            "SHIPPING": (
                "Commande en cours de livraison",
                f"Votre coursier {o.carrier_name or 'ETSLE'} est en route pour #{o.order_number}"
                + (f" (Suivi : {o.tracking_number})." if o.tracking_number else "."),
            ),
            "DELIVERED": (
                "Commande livrée — Donnez votre avis",
                f"Votre commande #{o.order_number} a été livrée ! Vous disposez de 30 jours pour noter chaque article individuellement.",
            ),
            "CANCELLED": ("Commande annulée", f"Votre commande #{o.order_number} a été annulée."),
        }
        title, msg = status_messages.get(
            data.status,
            (f"Statut commande #{o.order_number}", f"Nouveau statut : {data.status}"),
        )
        await create_notification(
            audience="CLIENT",
            recipient_id=o.user_id,
            category="ORDER",
            title=title,
            message=msg,
            link="/account?section=orders",
        )

    await record_audit(
        request.auth,
        "ORDER_STATUS_UPDATED",
        f"Commande #{o.order_number} : {prev_status} → {o.status} (paiement={o.payment_status})",
        "Order",
        str(o.uid),
    )

    return await _serialize_order(o)


@router.get("/v-ctrl-x9k/site-content", response=List[SiteContentSchema], auth=AsyncAdminAuthBearer())
async def admin_list_site_content(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    if not (request.auth.has_estle_perm("cms.manage") or request.auth.has_estle_perm("settings.manage")):
        raise HttpError(403, "Permission 'cms.manage' requise.")
    start, end = _clamp_pagination(limit, offset)
    return [
        item
        async for item in SiteContent.objects.filter().order_by(
            "section", "display_order", "key"
        )[start:end]
    ]


@router.put("/v-ctrl-x9k/site-content/{key}", response=SiteContentSchema, auth=AsyncAdminAuthBearer())
async def admin_update_site_content(request, key: str, data: AdminSiteContentPatchSchema):
    if not (request.auth.has_estle_perm("cms.manage") or request.auth.has_estle_perm("settings.manage")):
        raise HttpError(403, "Permission 'cms.manage' requise.")
    clean_key = slugify(key).replace("-", "_") or key.strip()
    item, created = await SiteContent.objects.aget_or_create(
        key=clean_key,
        defaults={
            "section": data.section.upper() if data.section else "GENERAL",
            "title": data.title,
            "subtitle": data.subtitle,
            "body": data.body,
            "cta_label": data.cta_label,
            "display_order": data.display_order,
            "is_active": data.is_active,
        },
    )
    if not created:
        item.section = data.section.upper() if data.section else item.section
        item.title = data.title
        item.subtitle = data.subtitle
        item.body = data.body
        item.cta_label = data.cta_label
        item.display_order = data.display_order
        item.is_active = data.is_active
        await item.asave()
    await record_audit(
        request.auth,
        "CMS_CONTENT_SAVED",
        "SiteContent",
        clean_key,
        f"CMS [{clean_key}] mis à jour",
    )
    return item


@router.delete("/v-ctrl-x9k/site-content/{key}", auth=AsyncAdminAuthBearer())
async def admin_delete_site_content(request, key: str):
    require_permission(request.auth, "cms.manage")
    deleted, _ = await SiteContent.objects.filter(key=key).adelete()
    if not deleted:
        raise HttpError(404, "Bloc CMS introuvable.")
    await record_audit(request.auth, "CMS_CONTENT_DELETED", "SiteContent", key, f"Bloc CMS [{key}] supprimé")
    return {"deleted": True, "key": key}


@router.get("/v-ctrl-x9k/announcements", response=List[SiteAnnouncementOutSchema], auth=AsyncAdminAuthBearer())
async def admin_list_announcements(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    require_permission(request.auth, "cms.manage")
    start, end = _clamp_pagination(limit, offset)
    return [
        a
        async for a in SiteAnnouncement.objects.filter().order_by(
            "display_order", "-created_at"
        )[start:end]
    ]


@router.post("/v-ctrl-x9k/announcements", response={201: SiteAnnouncementOutSchema}, auth=AsyncAdminAuthBearer())
async def admin_create_announcement(request, data: SiteAnnouncementWriteSchema):
    require_permission(request.auth, "cms.manage")
    a = await SiteAnnouncement.objects.acreate(
        title=data.title.strip(),
        message=data.message.strip(),
        link_url=data.link_url.strip(),
        link_label=data.link_label.strip(),
        display_style=data.display_style,
        theme_color=data.theme_color,
        placement=data.placement,
        display_order=data.display_order,
        is_active=data.is_active,
    )
    await record_audit(request.auth, "ANNOUNCEMENT_CREATED", "SiteAnnouncement", str(a.uid), f"Annonce {a.title}")
    return 201, a


@router.put("/v-ctrl-x9k/announcements/{announcement_id}", response=SiteAnnouncementOutSchema, auth=AsyncAdminAuthBearer())
async def admin_update_announcement(request, announcement_id: str, data: SiteAnnouncementWriteSchema):
    require_permission(request.auth, "cms.manage")
    ann_uid = parse_uuid(announcement_id, "Annonce introuvable.")
    a = await SiteAnnouncement.objects.filter(uid=ann_uid).afirst()
    if not a:
        raise HttpError(404, "Annonce introuvable.")
    a.title = data.title.strip()
    a.message = data.message.strip()
    a.link_url = data.link_url.strip()
    a.link_label = data.link_label.strip()
    a.display_style = data.display_style
    a.theme_color = data.theme_color
    a.placement = data.placement
    a.display_order = data.display_order
    a.is_active = data.is_active
    await a.asave()
    return a


@router.delete("/v-ctrl-x9k/announcements/{announcement_id}", auth=AsyncAdminAuthBearer())
async def admin_delete_announcement(request, announcement_id: str):
    require_permission(request.auth, "cms.manage")
    ann_uid = parse_uuid(announcement_id, "Annonce introuvable.")
    await SiteAnnouncement.objects.filter(uid=ann_uid).adelete()
    return {"deleted": True, "id": str(ann_uid)}


@router.get("/v-ctrl-x9k/faqs", response=List[FaqItemOutSchema], auth=AsyncAdminAuthBearer())
async def admin_list_faqs(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    require_permission(request.auth, "cms.manage")
    start, end = _clamp_pagination(limit, offset)
    return [f async for f in FaqItem.objects.filter().order_by("display_order", "id")[start:end]]


@router.post("/v-ctrl-x9k/faqs", response={201: FaqItemOutSchema}, auth=AsyncAdminAuthBearer())
async def admin_create_faq(request, data: FaqItemWriteSchema):
    require_permission(request.auth, "cms.manage")
    f = await FaqItem.objects.acreate(
        question=data.question.strip(),
        answer=data.answer.strip(),
        category=data.category.strip().upper() or "GÉNÉRAL",
        display_order=data.display_order,
        is_active=data.is_active,
    )
    await record_audit(request.auth, "FAQ_CREATED", "FaqItem", str(f.uid), f"FAQ {f.question[:40]}")
    return 201, f


@router.put("/v-ctrl-x9k/faqs/{faq_id}", response=FaqItemOutSchema, auth=AsyncAdminAuthBearer())
async def admin_update_faq(request, faq_id: str, data: FaqItemWriteSchema):
    require_permission(request.auth, "cms.manage")
    faq_uid = parse_uuid(faq_id, "Question FAQ introuvable.")
    f = await FaqItem.objects.filter(uid=faq_uid).afirst()
    if not f:
        raise HttpError(404, "Question FAQ introuvable.")
    f.question = data.question.strip()
    f.answer = data.answer.strip()
    f.category = data.category.strip().upper() or "GÉNÉRAL"
    f.display_order = data.display_order
    f.is_active = data.is_active
    await f.asave()
    return f


@router.delete("/v-ctrl-x9k/faqs/{faq_id}", auth=AsyncAdminAuthBearer())
async def admin_delete_faq(request, faq_id: str):
    require_permission(request.auth, "cms.manage")
    faq_uid = parse_uuid(faq_id, "Question FAQ introuvable.")
    await FaqItem.objects.filter(uid=faq_uid).adelete()
    return {"deleted": True, "id": str(faq_uid)}


@router.get("/v-ctrl-x9k/brand-news", response=List[BrandNewsOutSchema], auth=AsyncAdminAuthBearer())
async def admin_list_brand_news(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    require_permission(request.auth, "cms.manage")
    start, end = _clamp_pagination(limit, offset)
    return [
        n
        async for n in BrandNewsPost.objects.filter().order_by(
            "-is_featured", "display_order", "-created_at"
        )[start:end]
    ]


@router.post("/v-ctrl-x9k/brand-news", response={201: BrandNewsOutSchema}, auth=AsyncAdminAuthBearer())
async def admin_create_brand_news(request, data: BrandNewsWriteSchema):
    require_permission(request.auth, "cms.manage")
    n = await BrandNewsPost.objects.acreate(
        category=data.category,
        title=data.title.strip(),
        excerpt=data.excerpt.strip(),
        body=data.body.strip(),
        image_url=data.image_url.strip(),
        event_date=data.event_date.strip(),
        location=data.location.strip(),
        cta_label=data.cta_label.strip(),
        cta_url=data.cta_url.strip(),
        is_featured=data.is_featured,
        display_order=data.display_order,
        is_active=data.is_active,
    )
    await record_audit(
        request.auth,
        "BRAND_NEWS_CREATED",
        "BrandNewsPost",
        str(n.uid),
        f"Actualité Maison créée : {n.title[:50]}",
    )
    return 201, n


@router.put("/v-ctrl-x9k/brand-news/{news_id}", response=BrandNewsOutSchema, auth=AsyncAdminAuthBearer())
async def admin_update_brand_news(request, news_id: str, data: BrandNewsWriteSchema):
    require_permission(request.auth, "cms.manage")
    news_uid = parse_uuid(news_id, "Actualité introuvable.")
    n = await BrandNewsPost.objects.filter(uid=news_uid).afirst()
    if not n:
        raise HttpError(404, "Actualité introuvable.")
    n.category = data.category
    n.title = data.title.strip()
    n.excerpt = data.excerpt.strip()
    n.body = data.body.strip()
    n.image_url = data.image_url.strip()
    n.event_date = data.event_date.strip()
    n.location = data.location.strip()
    n.cta_label = data.cta_label.strip()
    n.cta_url = data.cta_url.strip()
    n.is_featured = data.is_featured
    n.display_order = data.display_order
    n.is_active = data.is_active
    await n.asave()
    return n


@router.delete("/v-ctrl-x9k/brand-news/{news_id}", auth=AsyncAdminAuthBearer())
async def admin_delete_brand_news(request, news_id: str):
    require_permission(request.auth, "cms.manage")
    news_uid = parse_uuid(news_id, "Actualité introuvable.")
    await BrandNewsPost.objects.filter(uid=news_uid).adelete()
    return {"deleted": True, "id": str(news_uid)}


@router.patch("/v-ctrl-x9k/payment-methods/{code}", response=PaymentMethodConfigSchema, auth=AsyncAdminAuthBearer())
async def admin_toggle_payment_method(request, code: str, data: AdminPaymentToggleSchema):
    require_permission(request.auth, "settings.manage")
    try:
        pm = await PaymentMethodConfig.objects.aget(code=code.upper())
    except PaymentMethodConfig.DoesNotExist:
        raise HttpError(404, "Passerelle de paiement introuvable.")

    pm.is_active = data.is_active
    if data.badge_label is not None:
        pm.badge_label = data.badge_label
    if data.instructions is not None:
        pm.instructions = data.instructions
    await pm.asave()
    return pm


# ============================================================================
# 5. LOOKS ÉDITORIAUX & SILHOUETTES "TRY THE LOOK" (PUBLIC & ADMIN)
# ============================================================================

@router.get("/looks", response=List[LookOutSchema])
async def list_looks(
    request,
    collection_slug: Optional[str] = None,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    start, end = _clamp_pagination(limit, offset)
    qs = Look.objects.filter(is_active=True).select_related("collection").prefetch_related(
        "pieces__product__collection",
        "pieces__product__images__media",
        "pieces__product__variants",
    )
    if collection_slug:
        qs = qs.filter(collection__slug=collection_slug)
    else:
        qs = qs.filter(Q(collection__isnull=True) | Q(collection__is_active=True))
    looks = [l async for l in qs.order_by("collection__showcase_index", "display_order", "id")[start:end]]
    return await _serialize_looks_batch(looks)


@router.get("/v-ctrl-x9k/looks", response=List[LookOutSchema], auth=AsyncAdminAuthBearer())
async def list_admin_looks(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    require_permission(request.auth, "looks.manage")
    start, end = _clamp_pagination(limit, offset)
    looks = [
        l
        async for l in Look.objects.filter()
        .select_related("collection")
        .prefetch_related(
            "pieces__product__collection",
            "pieces__product__images",
            "pieces__product__variants",
        )
        .order_by("display_order", "id")[start:end]
    ]
    return await _serialize_looks_batch(looks)


@router.post("/v-ctrl-x9k/looks", response={201: LookOutSchema}, auth=AsyncAdminAuthBearer())
async def create_look(request, payload: AdminLookWriteSchema):
    require_permission(request.auth, "looks.manage")
    @sync_to_async
    def _create():
        with transaction.atomic():
            col_obj = get_optional_by_uid(Collection, payload.collection_id)
            look = Look.objects.create(
                collection=col_obj,
                code=payload.code,
                title=payload.title,
                season=payload.season,
                silhouette_image=payload.silhouette_image,
                back_silhouette_image=(payload.back_silhouette_image or "").strip(),
                styling_notes=payload.styling_notes,
                coordinates=payload.coordinates,
                display_order=payload.display_order,
                is_active=payload.is_active,
            )
            for idx, piece_data in enumerate(payload.pieces):
                prod_obj = get_optional_by_uid(Product, piece_data.product_id)
                LookPiece.objects.create(
                    look=look,
                    role=piece_data.role,
                    product=prod_obj,
                    fallback_name=piece_data.fallback_name,
                    fallback_price_fcfa=piece_data.fallback_price_fcfa,
                    fallback_image=piece_data.fallback_image,
                    order=piece_data.order or idx,
                )
            return look

    look = await _create()
    count = await Look.objects.filter(id__lt=look.id, is_active=True).acount()
    data = await _serialize_look(look, count)
    return 201, data


@router.put("/v-ctrl-x9k/looks/{look_id}", response=LookOutSchema, auth=AsyncAdminAuthBearer())
async def update_look(request, look_id: str, payload: AdminLookWriteSchema):
    require_permission(request.auth, "looks.manage")
    look_uid = parse_uuid(look_id, "Look introuvable")
    @sync_to_async
    def _update():
        with transaction.atomic():
            try:
                look = Look.objects.get(uid=look_uid)
            except Look.DoesNotExist:
                raise HttpError(404, "Look introuvable")
            look.collection = get_optional_by_uid(Collection, payload.collection_id)
            look.code = payload.code
            look.title = payload.title
            look.season = payload.season
            look.silhouette_image = payload.silhouette_image
            look.back_silhouette_image = (payload.back_silhouette_image or "").strip()
            look.styling_notes = payload.styling_notes
            look.coordinates = payload.coordinates
            look.display_order = payload.display_order
            look.is_active = payload.is_active
            look.save()

            if payload.pieces is not None:
                look.pieces.all().delete()
                for idx, piece_data in enumerate(payload.pieces):
                    prod_obj = get_optional_by_uid(Product, piece_data.product_id)
                    LookPiece.objects.create(
                        look=look,
                        role=piece_data.role,
                        product=prod_obj,
                        fallback_name=piece_data.fallback_name,
                        fallback_price_fcfa=piece_data.fallback_price_fcfa,
                        fallback_image=piece_data.fallback_image,
                        order=piece_data.order or idx,
                    )
            return look

    look = await _update()
    count = await Look.objects.filter(id__lt=look.id, is_active=True).acount()
    return await _serialize_look(look, count)


@router.delete("/v-ctrl-x9k/looks/{look_id}", response=dict, auth=AsyncAdminAuthBearer())
async def delete_look(request, look_id: str):
    require_permission(request.auth, "looks.manage")
    look_uid = parse_uuid(look_id, "Look introuvable")
    @sync_to_async
    def _delete():
        deleted, _ = Look.objects.filter(uid=look_uid).delete()
        if not deleted:
            raise HttpError(404, "Look introuvable")
        return {"success": True, "message": "Look supprimé avec succès"}

    return await _delete()


# ============================================================================
# 6. NOTES & AVIS CLIENTS (DÉLAI 30 JOURS POST-LIVRAISON + MODÉRATION ADMIN)
# ============================================================================

def _serialize_review(r: ProductReview, include_email: bool = False) -> dict:
    author_name = f"{r.user.first_name} {r.user.last_name}".strip() or r.user.email.split("@")[0]
    first_img = ""
    prefetched = getattr(r.product, "_prefetched_objects_cache", {})
    if "images" in prefetched and prefetched["images"]:
        first_img = prefetched["images"][0].resolved_url
    else:
        img_obj = r.product.images.select_related("media").first()
        first_img = img_obj.resolved_url if img_obj else ""

    return {
        "id": str(r.uid),
        "product_id": str(r.product.uid),
        "product_name": r.product.name,
        "product_slug": r.product.slug,
        "product_image": first_img,
        "order_number": r.order.order_number,
        "author_name": author_name,
        "author_email": r.user.email if include_email else "",
        "rating": r.rating,
        "title": r.title,
        "comment": r.comment,
        "status": r.status,
        "moderation_note": r.moderation_note,
        "moderated_by_email": r.moderated_by.email if r.moderated_by else "",
        "moderated_at": r.moderated_at,
        "created_at": r.created_at,
    }


@router.get("/products/{slug}/reviews", response=ProductReviewsSummarySchema)
async def get_product_reviews(request, slug: str):
    try:
        product = await Product.objects.aget(slug=slug, is_active=True)
    except Product.DoesNotExist:
        raise HttpError(404, "Article introuvable.")

    user_id = None
    user_email = ""
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        token = auth_header.split(" ", 1)[1].strip()
        payload = decode_token(token)
        if payload and payload.get("token_type") == "access":
            user_id = payload.get("user_id")
            try:
                u = await User.objects.aget(id=user_id, is_active=True)
                user_email = u.email
            except User.DoesNotExist:
                user_id = None

    def _fetch():
        approved_qs = (
            ProductReview.objects.filter(
                product_id=product.id,
                status=ProductReview.StatusChoices.APPROVED,
            )
            .select_related("user", "order", "product", "moderated_by")
            .prefetch_related("product__images")
            .order_by("-created_at")
        )
        approved_list = list(approved_qs)
        review_count = len(approved_list)
        avg_rating = (
            round(sum(r.rating for r in approved_list) / review_count, 1)
            if review_count > 0
            else 0.0
        )
        dist = {"5": 0, "4": 0, "3": 0, "2": 0, "1": 0}
        for r in approved_list:
            k = str(r.rating)
            if k in dist:
                dist[k] += 1

        eligible_items = []
        my_reviews = []
        if user_id:
            my_rev_qs = (
                ProductReview.objects.filter(product_id=product.id, user_id=user_id)
                .select_related("user", "order", "product", "moderated_by")
                .prefetch_related("product__images")
                .order_by("-created_at")
            )
            my_reviews = [_serialize_review(r, include_email=False) for r in my_rev_qs]

            now = timezone.now()
            order_items = (
                OrderItem.objects.filter(
                    product_id=product.id,
                    order__status=Order.StatusChoices.DELIVERED,
                )
                .filter(Q(order__user_id=user_id) | Q(order__email__iexact=user_email))
                .select_related("order")
                .order_by("-order__delivered_at", "-order__updated_at")
            )
            reviewed_item_ids = set(
                ProductReview.objects.filter(
                    product_id=product.id, user_id=user_id
                ).values_list("order_item_id", flat=True)
            )
            for oi in order_items:
                if oi.id in reviewed_item_ids:
                    continue
                delivered_ts = oi.order.delivered_at or oi.order.updated_at or oi.order.created_at
                deadline = delivered_ts + timedelta(days=30)
                if now <= deadline:
                    days_left = max(1, (deadline - now).days + 1)
                    eligible_items.append(
                        {
                            "order_item_id": str(oi.uid),
                            "order_number": oi.order.order_number,
                            "size": oi.size,
                            "color_name": oi.color_name,
                            "delivered_at": delivered_ts,
                            "days_remaining": min(30, days_left),
                        }
                    )

        return {
            "average_rating": avg_rating,
            "review_count": review_count,
            "distribution": dist,
            "reviews": [_serialize_review(r, include_email=False) for r in approved_list],
            "can_review": len(eligible_items) > 0,
            "eligible_items": eligible_items,
            "my_reviews": my_reviews,
        }

    return await sync_to_async(_fetch)()


@router.post("/products/{slug}/reviews", response={201: ReviewOutSchema}, auth=AsyncAuthBearer())
async def create_product_review(request, slug: str, data: ReviewCreateSchema):
    user = request.auth
    try:
        product = await Product.objects.aget(slug=slug, is_active=True)
    except Product.DoesNotExist:
        raise HttpError(404, "Article introuvable.")

    def _create():
        oi_uid = parse_uuid(data.order_item_id, "Article de commande introuvable.")
        try:
            oi = (
                OrderItem.objects.select_related("order")
                .filter(Q(order__user_id=user.id) | Q(order__email__iexact=user.email))
                .get(uid=oi_uid, product_id=product.id)
            )
        except OrderItem.DoesNotExist:
            raise HttpError(
                403,
                "Vous ne pouvez noter cet article que si vous l'avez commandé et reçu.",
            )

        if oi.order.status != Order.StatusChoices.DELIVERED:
            raise HttpError(
                400,
                "Vous pourrez noter cet article dès que votre commande aura été livrée.",
            )

        delivered_ts = oi.order.delivered_at or oi.order.updated_at or oi.order.created_at
        if timezone.now() > delivered_ts + timedelta(days=30):
            raise HttpError(
                400,
                "Le délai de 30 jours après livraison pour noter cet article est expiré.",
            )

        if ProductReview.objects.filter(order_item_id=oi.id).exists():
            raise HttpError(400, "Vous avez déjà soumis une note pour cet article.")

        rev = ProductReview.objects.create(
            product=product,
            user=user,
            order=oi.order,
            order_item=oi,
            rating=data.rating,
            title=data.title.strip(),
            comment=data.comment.strip(),
            status=ProductReview.StatusChoices.PENDING,
        )
        rev = (
            ProductReview.objects.select_related("user", "order", "product", "moderated_by")
            .prefetch_related("product__images")
            .get(id=rev.id)
        )
        return _serialize_review(rev, include_email=False)

    created_data = await sync_to_async(_create)()

    await create_notification(
        audience="ADMIN",
        required_permission="reviews.manage",
        category="REVIEW",
        title=f"Nouvel avis à valider ({data.rating}★) — {product.name}",
        message=f"{created_data['author_name']} a laissé un avis sur {product.name} (Commande #{created_data['order_number']}).",
        link="/obsidian-atelier-x9k/reviews",
    )

    return 201, created_data


@router.get("/v-ctrl-x9k/reviews", response=List[ReviewOutSchema], auth=AsyncAdminAuthBearer())
async def admin_list_reviews(
    request,
    status: Optional[str] = None,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    require_permission(request.auth, "reviews.manage")
    start, end = _clamp_pagination(limit, offset)

    def _fetch():
        qs = (
            ProductReview.objects.select_related("user", "order", "product", "moderated_by")
            .prefetch_related("product__images")
            .order_by("-created_at")
        )
        if status and status.upper() in ("PENDING", "APPROVED", "REJECTED"):
            qs = qs.filter(status=status.upper())
        return [_serialize_review(r, include_email=True) for r in qs[start:end]]

    return await sync_to_async(_fetch)()


@router.patch("/v-ctrl-x9k/reviews/{review_id}", response=ReviewOutSchema, auth=AsyncAdminAuthBearer())
async def admin_moderate_review(request, review_id: str, data: AdminReviewModerateSchema):
    require_permission(request.auth, "reviews.manage")
    rev_uid = parse_uuid(review_id, "Avis introuvable.")

    def _moderate():
        try:
            rev = (
                ProductReview.objects.select_related("user", "order", "product", "moderated_by")
                .prefetch_related("product__images")
                .get(uid=rev_uid)
            )
        except ProductReview.DoesNotExist:
            raise HttpError(404, "Avis introuvable.")

        rev.status = data.status
        rev.moderation_note = data.moderation_note.strip()
        rev.moderated_by = request.auth
        rev.moderated_at = timezone.now()
        rev.save()
        return rev, _serialize_review(rev, include_email=True)

    rev, serialized = await sync_to_async(_moderate)()

    await record_audit(
        request.auth,
        "REVIEW_MODERATED",
        f"Avis {rev.rating}★ sur {rev.product.name} → {rev.status}",
        "ProductReview",
        str(rev.uid),
    )

    if rev.status == ProductReview.StatusChoices.APPROVED:
        await create_notification(
            audience="CLIENT",
            recipient_id=rev.user_id,
            category="REVIEW",
            title=f"Votre avis sur {rev.product.name} est publié !",
            message=f"Merci pour votre note de {rev.rating}★. Votre avis a été validé par notre équipe et est désormais visible.",
            link=f"/product/{rev.product.slug}#reviews",
        )
    elif rev.status == ProductReview.StatusChoices.REJECTED:
        note_suffix = f" Motif : {rev.moderation_note}" if rev.moderation_note else ""
        await create_notification(
            audience="CLIENT",
            recipient_id=rev.user_id,
            category="REVIEW",
            title=f"Votre avis sur {rev.product.name} n'a pas été retenu",
            message=f"Votre avis soumis pour {rev.product.name} n'a pas pu être publié.{note_suffix}",
            link=f"/product/{rev.product.slug}#reviews",
        )

    return serialized


@router.delete("/v-ctrl-x9k/reviews/{review_id}", auth=AsyncAdminAuthBearer())
async def admin_delete_review(request, review_id: str):
    require_permission(request.auth, "reviews.manage")
    rev_uid = parse_uuid(review_id, "Avis introuvable.")
    deleted, _ = await ProductReview.objects.filter(uid=rev_uid).adelete()
    if not deleted:
        raise HttpError(404, "Avis introuvable.")
    await record_audit(
        request.auth,
        "REVIEW_DELETED",
        f"Avis supprimé ({rev_uid})",
        "ProductReview",
        str(rev_uid),
    )
    return {"ok": True}


# ============================================================================
# 7. CODES PROMO, WISHLIST, SUIVI PUBLIC, RETOURS RMA, ALERTES STOCK, NEWSLETTER, UPLOAD & WEBHOOKS
# ============================================================================

@router.post("/promos/validate", response=PromoValidateOutSchema)
async def validate_promo_code(request, data: PromoValidateInSchema):
    code = data.code.strip().upper()
    promo = await PromoCode.objects.filter(code=code, is_active=True).afirst()
    if not promo:
        return {
            "valid": False,
            "code": code,
            "discount_type": "",
            "discount_fcfa": 0,
            "free_shipping": False,
            "message": "Code promo invalide ou expiré.",
        }
    if promo.expires_at and promo.expires_at < timezone.now():
        return {
            "valid": False,
            "code": promo.code,
            "discount_type": promo.discount_type,
            "discount_fcfa": 0,
            "free_shipping": False,
            "message": "Ce code promo a expiré.",
        }
    if promo.max_uses > 0 and promo.uses_count >= promo.max_uses:
        return {
            "valid": False,
            "code": promo.code,
            "discount_type": promo.discount_type,
            "discount_fcfa": 0,
            "free_shipping": False,
            "message": "Ce code promo a atteint sa limite d'utilisation.",
        }
    caller_user = await optional_authenticate_request(request)
    if await promo.assigned_users.aexists():
        is_allowed = bool(
            caller_user and await promo.assigned_users.filter(id=caller_user.id).aexists()
        )
        if not is_allowed:
            return {
                "valid": False,
                "code": promo.code,
                "discount_type": promo.discount_type,
                "discount_fcfa": 0,
                "free_shipping": False,
                "message": "Ce code privilège est personnel et réservé à un client spécifique. Connectez-vous au compte concerné pour l'utiliser.",
            }
    if int(getattr(promo, "max_uses_per_customer", 0) or 0) > 0:
        cust_q = Q()
        if caller_user:
            cust_q |= Q(user_id=caller_user.id)
        clean_email = (data.email or (caller_user.email if caller_user else "") or "").strip().lower()
        if clean_email:
            cust_q |= Q(email__iexact=clean_email)
        if cust_q:
            used_by_customer = await (
                Order.objects.filter(cust_q, promo_code__iexact=promo.code)
                .exclude(status=Order.StatusChoices.CANCELLED)
                .acount()
            )
            if used_by_customer >= int(promo.max_uses_per_customer):
                return {
                    "valid": False,
                    "code": promo.code,
                    "discount_type": promo.discount_type,
                    "discount_fcfa": 0,
                    "free_shipping": False,
                    "message": f"Vous avez déjà utilisé ce code promo (limité à {promo.max_uses_per_customer} utilisation(s) par client).",
                }
    if data.subtotal_fcfa < promo.min_order_fcfa:
        return {
            "valid": False,
            "code": promo.code,
            "discount_type": promo.discount_type,
            "discount_fcfa": 0,
            "free_shipping": False,
            "message": f"Minimum d'achat requis : {promo.min_order_fcfa:,} FCFA.".replace(",", " "),
        }

    discount_fcfa = 0
    free_shipping = False
    if promo.discount_type == PromoCode.DiscountTypeChoices.PERCENT:
        discount_fcfa = int(round(data.subtotal_fcfa * min(100, promo.discount_value) / 100))
        msg = f"Réduction de -{promo.discount_value}% appliquée !"
    elif promo.discount_type == PromoCode.DiscountTypeChoices.FIXED:
        discount_fcfa = min(data.subtotal_fcfa, promo.discount_value)
        msg = f"Réduction de -{discount_fcfa:,} FCFA appliquée !".replace(",", " ")
    else:
        free_shipping = True
        msg = "Livraison offerte appliquée !"

    return {
        "valid": True,
        "code": promo.code,
        "discount_type": promo.discount_type,
        "discount_fcfa": discount_fcfa,
        "free_shipping": free_shipping,
        "message": msg,
    }


async def _serialize_promo_async(p: PromoCode) -> dict:
    assigned = [
        {
            "id": str(u.uid),
            "email": u.email,
            "full_name": f"{u.first_name or ''} {u.last_name or ''}".strip() or u.email,
        }
        async for u in p.assigned_users.all().order_by("email")
    ]
    return {
        "id": p.uid,
        "code": p.code,
        "description": p.description,
        "discount_type": p.discount_type,
        "discount_value": p.discount_value,
        "min_order_fcfa": p.min_order_fcfa,
        "max_uses": p.max_uses,
        "max_uses_per_customer": int(getattr(p, "max_uses_per_customer", 0) or 0),
        "uses_count": p.uses_count,
        "expires_at": p.expires_at,
        "is_active": p.is_active,
        "is_exclusive": len(assigned) > 0,
        "assigned_users": assigned,
        "created_at": p.created_at,
    }


@router.get("/my-coupons", response=List[CustomerCouponItemSchema], auth=AsyncAuthBearer())
async def list_my_coupons(request):
    """
    Retourne tous les coupons personnels du client connecté :
    1. Coupons Avoir issus de ses retours (avec statut réel : DISPONIBLE, GELÉ, TRANSFÉRÉ, UTILISÉ, EXPIRÉ)
    2. Coupons Privilèges / Remises personnelles attribués exclusivement à ce client par l'administration.
    """
    user = request.auth

    def _build_sync() -> list[dict]:
        now = timezone.now()
        out: list[dict] = []
        return_codes: set[str] = set()

        # 1. Coupons Avoir issus des retours du client
        rmas = list(
            ReturnRequest.objects.filter(user_id=user.id)
            .exclude(issued_coupon_code="")
            .select_related("order")
            .order_by("-coupon_issued_at", "-created_at")
        )
        rma_codes = [r.issued_coupon_code for r in rmas]
        promos_by_code = {p.code: p for p in PromoCode.objects.filter(code__in=rma_codes)}

        for r in rmas:
            code = r.issued_coupon_code
            return_codes.add(code)
            p = promos_by_code.get(code)
            uses = int(p.uses_count or 0) if p else 0
            expired = bool(p and p.expires_at and p.expires_at < now)
            if r.cashout_status == ReturnRequest.CashoutStatusChoices.TRANSFERRED:
                badge = "TRANSFÉRÉ"
            elif r.cashout_status in (
                ReturnRequest.CashoutStatusChoices.REQUESTED,
                ReturnRequest.CashoutStatusChoices.APPROVED,
            ):
                badge = "GELÉ"
            elif uses > 0:
                badge = "UTILISÉ"
            elif expired:
                badge = "EXPIRÉ"
            elif p and p.is_active:
                badge = "DISPONIBLE"
            else:
                badge = "INACTIF"

            out.append(
                {
                    "id": str(p.uid) if p else str(r.uid),
                    "code": code,
                    "description": (p.description if p else "") or f"Coupon Avoir retour #{r.order.order_number}",
                    "source": "RETURN",
                    "discount_type": "FIXED",
                    "discount_value": int(r.refund_amount_fcfa or (p.discount_value if p else 0)),
                    "min_order_fcfa": int(p.min_order_fcfa if p else 0),
                    "max_uses": int(p.max_uses if p else 1),
                    "max_uses_per_customer": 1,
                    "uses_count": uses,
                    "customer_uses_count": uses,
                    "expires_at": p.expires_at if p else None,
                    "is_active": bool(p and p.is_active),
                    "status_badge": badge,
                    "return_id": str(r.uid),
                    "order_number": r.order.order_number,
                    "item_label": r.item_label or "",
                    "cashout_status": r.cashout_status or "NONE",
                    "cashout_transfer_reference": r.cashout_transfer_reference or "",
                    "created_at": r.coupon_issued_at or r.created_at,
                }
            )

        # 2. Coupons Privilèges / Remises personnelles attribués par l'admin
        assigned_promos = list(
            PromoCode.objects.filter(assigned_users=user)
            .exclude(code__in=return_codes)
            .order_by("-created_at")
        )
        for p in assigned_promos:
            cust_uses = (
                Order.objects.filter(
                    Q(user_id=user.id) | Q(email__iexact=user.email),
                    promo_code__iexact=p.code,
                )
                .exclude(status=Order.StatusChoices.CANCELLED)
                .count()
            )
            expired = bool(p.expires_at and p.expires_at < now)
            global_exhausted = p.max_uses > 0 and p.uses_count >= p.max_uses
            cust_exhausted = (
                int(p.max_uses_per_customer or 0) > 0
                and cust_uses >= int(p.max_uses_per_customer)
            )
            if cust_exhausted or global_exhausted:
                badge = "UTILISÉ"
            elif expired:
                badge = "EXPIRÉ"
            elif not p.is_active:
                badge = "INACTIF"
            else:
                badge = "DISPONIBLE"

            out.append(
                {
                    "id": str(p.uid),
                    "code": p.code,
                    "description": p.description or "Code privilège personnel ETSLE",
                    "source": "ASSIGNED",
                    "discount_type": p.discount_type,
                    "discount_value": int(p.discount_value),
                    "min_order_fcfa": int(p.min_order_fcfa),
                    "max_uses": int(p.max_uses),
                    "max_uses_per_customer": int(p.max_uses_per_customer or 0),
                    "uses_count": int(p.uses_count),
                    "customer_uses_count": int(cust_uses),
                    "expires_at": p.expires_at,
                    "is_active": bool(p.is_active),
                    "status_badge": badge,
                    "return_id": None,
                    "order_number": "",
                    "item_label": "",
                    "cashout_status": "NONE",
                    "cashout_transfer_reference": "",
                    "created_at": p.created_at,
                }
            )
        return out

    return await sync_to_async(_build_sync, thread_sensitive=True)()


@router.get("/v-ctrl-x9k/promos", response=List[PromoCodeOutSchema], auth=AsyncAdminAuthBearer())
async def admin_list_promos(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    require_permission(request.auth, "settings.manage")
    start, end = _clamp_pagination(limit, offset)
    promos = [p async for p in PromoCode.objects.filter().order_by("-created_at")[start:end]]
    return [await _serialize_promo_async(p) for p in promos]


@router.post("/v-ctrl-x9k/promos", response={201: PromoCodeOutSchema}, auth=AsyncAdminAuthBearer())
async def admin_create_promo(request, data: PromoCodeWriteSchema):
    require_permission(request.auth, "settings.manage")
    code = data.code.strip().upper()
    if await PromoCode.objects.filter(code=code).aexists():
        raise HttpError(400, f"Le code promo '{code}' existe déjà.")
    p = await PromoCode.objects.acreate(
        code=code,
        description=data.description,
        discount_type=data.discount_type,
        discount_value=data.discount_value,
        min_order_fcfa=data.min_order_fcfa,
        max_uses=data.max_uses,
        max_uses_per_customer=data.max_uses_per_customer,
        expires_at=data.expires_at,
        is_active=data.is_active,
    )
    assigned_users_list = []
    if data.assigned_user_ids:
        from django.contrib.auth import get_user_model
        UserModel = get_user_model()
        uids = [parse_uuid(uid_str, "Client introuvable.") for uid_str in data.assigned_user_ids]
        assigned_users_list = [u async for u in UserModel.objects.filter(uid__in=uids)]
        if assigned_users_list:
            await p.assigned_users.aset(assigned_users_list)
            val_label = (
                f"-{p.discount_value}%"
                if p.discount_type == "PERCENT"
                else f"-{p.discount_value:,} FCFA".replace(",", " ")
                if p.discount_type == "FIXED"
                else "Livraison offerte"
            )
            for u in assigned_users_list:
                await create_notification(
                    audience="CLIENT",
                    recipient_id=u.id,
                    category="ORDER",
                    title=f"Code privilège personnel : {p.code}",
                    message=f"La Maison ETSLE vous a attribué un code personnel ({val_label}) : {p.code}. Retrouvez-le dans Mes Coupons & Avoirs.",
                    link="/account/coupons",
                )
    await record_audit(
        request.auth,
        "PROMO_CREATED",
        f"Code promo {p.code}"
        + (f" (privé : {len(assigned_users_list)} client(s))" if assigned_users_list else " (public)"),
        "PromoCode",
        str(p.uid),
    )
    return 201, await _serialize_promo_async(p)


@router.put("/v-ctrl-x9k/promos/{promo_id}", response=PromoCodeOutSchema, auth=AsyncAdminAuthBearer())
async def admin_update_promo(request, promo_id: str, data: PromoCodeWriteSchema):
    require_permission(request.auth, "settings.manage")
    promo_uid = parse_uuid(promo_id, "Code promo introuvable.")
    p = await PromoCode.objects.filter(uid=promo_uid).afirst()
    if not p:
        raise HttpError(404, "Code promo introuvable.")
    prev_user_ids = {u.id async for u in p.assigned_users.all()}
    p.code = data.code.strip().upper()
    p.description = data.description
    p.discount_type = data.discount_type
    p.discount_value = data.discount_value
    p.min_order_fcfa = data.min_order_fcfa
    p.max_uses = data.max_uses
    p.max_uses_per_customer = data.max_uses_per_customer
    p.expires_at = data.expires_at
    p.is_active = data.is_active
    await p.asave()

    from django.contrib.auth import get_user_model
    UserModel = get_user_model()
    uids = [parse_uuid(uid_str, "Client introuvable.") for uid_str in (data.assigned_user_ids or [])]
    assigned_users_list = [u async for u in UserModel.objects.filter(uid__in=uids)] if uids else []
    await p.assigned_users.aset(assigned_users_list)
    newly_assigned = [u for u in assigned_users_list if u.id not in prev_user_ids]
    if newly_assigned:
        for u in newly_assigned:
            await create_notification(
                audience="CLIENT",
                recipient_id=u.id,
                category="ORDER",
                title=f"Code privilège personnel : {p.code}",
                message=f"La Maison ETSLE vous a attribué le code personnel {p.code}. Retrouvez-le dans Mes Coupons & Avoirs.",
                link="/account/coupons",
            )
    await record_audit(
        request.auth,
        "PROMO_UPDATED",
        f"Code promo {p.code} mis à jour ({p.discount_type} {p.discount_value}, actif={p.is_active}, clients={len(assigned_users_list)})",
        "PromoCode",
        str(p.uid),
    )
    return await _serialize_promo_async(p)


@router.delete("/v-ctrl-x9k/promos/{promo_id}", auth=AsyncAdminAuthBearer())
async def admin_delete_promo(request, promo_id: str):
    require_permission(request.auth, "settings.manage")
    promo_uid = parse_uuid(promo_id, "Code promo introuvable.")
    await PromoCode.objects.filter(uid=promo_uid).adelete()
    return {"deleted": True, "id": str(promo_uid)}


# --- WISHLIST (LISTE D'ENVIES) ---
@router.get("/wishlist", response=List[ProductSchema], auth=AsyncAuthBearer())
async def get_my_wishlist(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    start, end = _clamp_pagination(limit, offset)
    items = [
        w
        async for w in WishlistItem.objects.filter(user_id=request.auth.id)
        .select_related("product", "product__collection", "product__subcategory")
        .prefetch_related("product__images__media", "product__variants")
        .order_by("-created_at")[start:end]
    ]
    active_products = [w.product for w in items if w.product and w.product.is_active]
    rating_map = await _get_rating_stats_map([p.id for p in active_products])
    out = []
    for p in active_products:
        out.append(await _serialize_product(p, rating_map=rating_map))
    return out


@router.post("/wishlist/toggle/{product_id}", auth=AsyncAuthBearer())
async def toggle_wishlist_item(request, product_id: str):
    prod_uid = parse_uuid(product_id, "Produit introuvable.")
    product = await Product.objects.filter(uid=prod_uid, is_active=True).only("id", "uid").afirst()
    if not product:
        raise HttpError(404, "Produit introuvable.")
    existing = await WishlistItem.objects.filter(
        user_id=request.auth.id, product_id=product.id
    ).afirst()
    if existing:
        await existing.adelete()
        return {"wishlisted": False, "product_id": str(product.uid)}
    await WishlistItem.objects.acreate(user_id=request.auth.id, product_id=product.id)
    return {"wishlisted": True, "product_id": str(product.uid)}


# --- DEMANDES DE RETOUR / ÉCHANGE, COUPONS AVOIR & RETRAIT EN ARGENT RÉEL (RMA) ---
def _serialize_return(r: ReturnRequest, promo: Optional[PromoCode] = None) -> dict:
    coupon_is_used = bool(promo and int(promo.uses_count or 0) > 0)
    coupon_is_active = bool(promo and promo.is_active and not coupon_is_used)
    coupon_expires_at = promo.expires_at if promo else None
    return {
        "id": str(r.uid),
        "order_id": str(r.order.uid),
        "order_number": r.order.order_number,
        "order_item_id": str(r.order_item.uid) if r.order_item_id and getattr(r, "order_item", None) else None,
        "quantity": int(r.quantity or 1),
        "item_label": r.item_label or "",
        "refund_amount_fcfa": int(r.refund_amount_fcfa or 0),
        "issued_coupon_code": r.issued_coupon_code or "",
        "coupon_issued_at": r.coupon_issued_at,
        "coupon_is_used": coupon_is_used,
        "coupon_is_active": coupon_is_active,
        "coupon_expires_at": coupon_expires_at,
        "item_received_in_premises": bool(r.item_received_in_premises),
        "item_received_at": r.item_received_at,
        "item_received_by": r.item_received_by or "",
        "cashout_status": r.cashout_status or ReturnRequest.CashoutStatusChoices.NONE,
        "cashout_method": r.cashout_method or "",
        "cashout_account_name": r.cashout_account_name or "",
        "cashout_account_details": r.cashout_account_details or "",
        "cashout_requested_at": r.cashout_requested_at,
        "cashout_processed_at": r.cashout_processed_at,
        "cashout_transfer_reference": r.cashout_transfer_reference or "",
        "cashout_admin_note": r.cashout_admin_note or "",
        "customer_name": r.order.full_name,
        "customer_email": r.order.email,
        "request_type": r.request_type,
        "reason": r.reason,
        "desired_size": r.desired_size,
        "details": r.details,
        "status": r.status,
        "admin_note": r.admin_note,
        "created_at": r.created_at,
    }


async def _serialize_returns_async(rows: list[ReturnRequest]) -> list[dict]:
    codes = [r.issued_coupon_code for r in rows if r.issued_coupon_code]
    promo_map: dict[str, PromoCode] = {}
    if codes:
        async for p in PromoCode.objects.filter(code__in=codes):
            promo_map[p.code] = p
    return [_serialize_return(r, promo_map.get(r.issued_coupon_code)) for r in rows]


async def _serialize_return_async(r: ReturnRequest) -> dict:
    promo = None
    if r.issued_coupon_code:
        promo = await PromoCode.objects.filter(code=r.issued_coupon_code).afirst()
    return _serialize_return(r, promo)


def _issue_return_coupon_sync(ret_uid) -> tuple[ReturnRequest, bool]:
    """
    Génère atomiquement et de façon strictement idempotente un Coupon Avoir unique (max_uses=1, FIXED FCFA)
    lié à une demande de retour validée. Utilisable immédiatement sur tout nouvel achat (Shop, Footwear,
    Accessoires, Try The Look 360°).
    """
    with transaction.atomic():
        r = (
            ReturnRequest.objects.select_for_update()
            .select_related("order", "order_item")
            .filter(uid=ret_uid)
            .first()
        )
        if not r:
            raise HttpError(404, "Demande RMA introuvable.")
        if r.status == ReturnRequest.StatusChoices.REJECTED:
            raise HttpError(400, "Impossible d'émettre un coupon avoir pour une demande refusée.")
        if r.issued_coupon_code:
            return r, False

        amount = int(r.refund_amount_fcfa or 0)
        if amount <= 0:
            if r.order_item:
                amount = int(r.order_item.unit_price_fcfa) * max(1, int(r.quantity or 1))
            else:
                amount = int(r.order.subtotal_fcfa or r.order.total_fcfa)
        if amount <= 0:
            raise HttpError(400, "Montant de l'avoir nul ou invalide.")

        company_cfg = CompanySettings.get_solo()
        validity_days = max(7, int(getattr(company_cfg, "coupon_validity_days", 90) or 90))

        # Générer un code unique à forte entropie AVOIR-XXXXXXXX
        code = ""
        for _ in range(10):
            candidate = f"AVOIR-{uuid.uuid4().hex[:8].upper()}"
            if not PromoCode.objects.filter(code=candidate).exists():
                code = candidate
                break
        if not code:
            raise HttpError(500, "Impossible de générer un code avoir unique.")

        created_promo = PromoCode.objects.create(
            code=code,
            description=f"Avoir retour #{r.order.order_number}" + (f" ({r.item_label})" if r.item_label else ""),
            discount_type=PromoCode.DiscountTypeChoices.FIXED,
            discount_value=amount,
            min_order_fcfa=0,
            max_uses=1,
            max_uses_per_customer=1,
            expires_at=timezone.now() + timedelta(days=validity_days),
            is_active=True,
        )
        if r.user_id:
            created_promo.assigned_users.add(r.user_id)
        r.refund_amount_fcfa = amount
        r.issued_coupon_code = code
        r.coupon_issued_at = timezone.now()
        if r.status == ReturnRequest.StatusChoices.PENDING:
            r.status = ReturnRequest.StatusChoices.APPROVED
        r.save(
            update_fields=[
                "refund_amount_fcfa",
                "issued_coupon_code",
                "coupon_issued_at",
                "status",
                "updated_at",
            ]
        )
        return r, True


@router.post("/orders/{order_number}/return-request", response={201: ReturnRequestOutSchema}, auth=AsyncAuthBearer())
async def create_return_request(request, order_number: str, data: ReturnRequestCreateSchema):
    order = await Order.objects.filter(order_number=order_number, user_id=request.auth.id).afirst()
    if not order:
        raise HttpError(404, "Commande introuvable dans votre espace client.")
    if order.status != Order.StatusChoices.DELIVERED:
        raise HttpError(400, "Une demande de retour ou d'échange est possible uniquement après livraison.")
    if order.payment_status != Order.PaymentStatusChoices.PAID:
        raise HttpError(400, "Un retour ou coupon avoir ne peut être demandé que sur une commande réglée.")
    company_cfg = await sync_to_async(CompanySettings.get_solo)()
    return_window_days = max(1, int(getattr(company_cfg, "return_window_days", 14) or 14))
    if order.delivered_at and (timezone.now() - order.delivered_at) > timedelta(days=return_window_days):
        raise HttpError(
            400,
            f"Le délai de {return_window_days} jours après livraison pour demander un retour est dépassé.",
        )

    def _create_rma_atomic():
        with transaction.atomic():
            # Verrouillage pessimiste de la commande pour empêcher toute race condition / double demande
            locked_order = Order.objects.select_for_update().get(id=order.id)
            active_rmas = ReturnRequest.objects.filter(order_id=locked_order.id).exclude(
                status=ReturnRequest.StatusChoices.REJECTED
            )

            # Montant net réellement payé pour les articles (hors frais de port, remise déduite)
            order_subtotal = max(1, int(locked_order.subtotal_fcfa or locked_order.total_fcfa or 1))
            net_paid_items = max(0, int(locked_order.subtotal_fcfa or 0) - int(locked_order.discount_fcfa or 0))
            already_refunded_total = sum(active_rmas.values_list("refund_amount_fcfa", flat=True))
            remaining_refundable_fcfa = max(0, net_paid_items - int(already_refunded_total))

            order_item = None
            qty = max(1, int(data.quantity or 1))
            item_label = "Commande complète"
            refund_amount = remaining_refundable_fcfa

            if data.order_item_id:
                if active_rmas.filter(order_item__isnull=True).exists():
                    raise HttpError(
                        400,
                        "Une demande de retour sur la commande complète est déjà en cours.",
                    )
                oi_uid = parse_uuid(data.order_item_id, "Article de commande introuvable.")
                order_item = OrderItem.objects.filter(uid=oi_uid, order_id=locked_order.id).first()
                if not order_item:
                    raise HttpError(404, "Cet article n'appartient pas à cette commande.")
                # Anti-fraude : vérifier que la quantité totale retournée ne dépasse pas la quantité achetée
                already_requested = sum(
                    active_rmas.filter(order_item_id=order_item.id).values_list("quantity", flat=True)
                )
                remaining_qty = max(0, int(order_item.quantity) - int(already_requested))
                if remaining_qty <= 0:
                    raise HttpError(400, "Une demande de retour est déjà enregistrée pour cet article.")
                if qty > remaining_qty:
                    raise HttpError(
                        400,
                        f"Quantité maximale retournable pour cet article : {remaining_qty}.",
                    )
                item_label = f"{order_item.product_name} ({order_item.size} / {order_item.color_name}) × {qty}"
                raw_item_amount = int(order_item.unit_price_fcfa) * qty
                # Prorata si un code promo avait été utilisé sur la commande d'origine
                prorated_amount = int(round(raw_item_amount * (net_paid_items / order_subtotal)))
                refund_amount = min(remaining_refundable_fcfa, prorated_amount)
            else:
                if active_rmas.exists():
                    raise HttpError(
                        400,
                        "Une demande de retour (complète ou sur un article) est déjà en cours pour cette commande.",
                    )

            rma = ReturnRequest.objects.create(
                order=locked_order,
                order_item=order_item,
                quantity=qty,
                item_label=item_label[:220],
                refund_amount_fcfa=refund_amount,
                user=request.auth,
                request_type=data.request_type,
                reason=data.reason.strip(),
                desired_size=data.desired_size.strip(),
                details=data.details.strip(),
            )
            rma.order = locked_order
            rma.order_item = order_item
            return rma

    rma = await sync_to_async(_create_rma_atomic, thread_sensitive=True)()
    await create_notification(
        audience="ADMIN",
        required_permission="orders.manage",
        category="ORDER",
        title=f"Demande {rma.request_type} — #{order.order_number}",
        message=f"{order.full_name} ({rma.item_label}) : {rma.reason}",
        link="/obsidian-atelier-x9k/returns",
    )
    r_subj, r_html = render_rma_email(order.order_number, order.full_name, rma.request_type, rma.status, rma.reason)
    fire_and_forget_email(to=order.email, subject=r_subj, html_body=r_html)
    company_cfg = await sync_to_async(CompanySettings.get_solo)()
    team_emails = [
        e.strip()
        for e in (company_cfg.form_recipient_email or os.getenv("ESTLE_TEAM_EMAIL", "estlecotedivoire@gmail.com")).split(",")
        if e.strip()
    ]
    send_or_defer_email(
        to=team_emails,
        subject=f"[RMA] {r_subj}",
        html_body=r_html,
        reply_to=order.email,
        category="TEAM_RMA",
    )
    return 201, _serialize_return(rma)


@router.get("/orders/my/returns", response=List[ReturnRequestOutSchema], auth=AsyncAuthBearer())
async def list_my_returns(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    start, end = _clamp_pagination(limit, offset)
    rows = [
        r
        async for r in ReturnRequest.objects.filter(user_id=request.auth.id)
        .select_related("order", "order_item")
        .order_by("-created_at")[start:end]
    ]
    return await _serialize_returns_async(rows)


@router.get("/v-ctrl-x9k/returns", response=List[ReturnRequestOutSchema], auth=AsyncAdminAuthBearer())
async def admin_list_returns(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    require_permission(request.auth, "orders.view")
    start, end = _clamp_pagination(limit, offset)
    rows = [
        r
        async for r in ReturnRequest.objects.filter()
        .select_related("order", "order_item")
        .order_by("-created_at")[start:end]
    ]
    return await _serialize_returns_async(rows)


@router.patch("/v-ctrl-x9k/returns/{return_id}", response=ReturnRequestOutSchema, auth=AsyncAdminAuthBearer())
async def admin_update_return(request, return_id: str, data: AdminReturnPatchSchema):
    require_permission(request.auth, "orders.manage")
    ret_uid = parse_uuid(return_id, "Demande RMA introuvable.")
    r = await ReturnRequest.objects.select_related("order", "order_item").filter(uid=ret_uid).afirst()
    if not r:
        raise HttpError(404, "Demande RMA introuvable.")
    r.status = data.status
    r.admin_note = data.admin_note.strip()
    await r.asave(update_fields=["status", "admin_note", "updated_at"])

    coupon_just_issued = False
    if data.issue_coupon and r.status in (
        ReturnRequest.StatusChoices.APPROVED,
        ReturnRequest.StatusChoices.COMPLETED,
    ):
        r, coupon_just_issued = await sync_to_async(_issue_return_coupon_sync, thread_sensitive=True)(ret_uid)

    await record_audit(
        request.auth,
        "RMA_COUPON_ISSUED" if coupon_just_issued else "RMA_UPDATED",
        f"RMA #{r.order.order_number} ({r.item_label or 'commande'}) → {r.status}"
        + (f" | Coupon Avoir émis : {r.issued_coupon_code} ({r.refund_amount_fcfa} FCFA)" if coupon_just_issued else ""),
        "ReturnRequest",
        str(r.uid),
    )

    coupon_msg = (
        f" Votre code avoir personnel valable 90 jours : {r.issued_coupon_code} ({r.refund_amount_fcfa:,} FCFA).".replace(",", " ")
        if r.issued_coupon_code
        else ""
    )
    if r.user_id:
        await create_notification(
            audience="CLIENT",
            recipient_id=r.user_id,
            category="ORDER",
            title=f"Retour #{r.order.order_number} : {r.status}",
            message=(r.admin_note or f"Votre demande est désormais : {r.status}.") + coupon_msg,
            link="/returns",
        )
    r_subj, r_html = render_rma_email(
        r.order.order_number,
        r.order.full_name,
        r.request_type,
        r.status,
        (r.admin_note or "") + coupon_msg,
    )
    fire_and_forget_email(to=r.order.email, subject=r_subj, html_body=r_html)
    return await _serialize_return_async(r)


@router.post("/v-ctrl-x9k/returns/{return_id}/issue-coupon", response=ReturnRequestOutSchema, auth=AsyncAdminAuthBearer())
async def admin_issue_return_coupon(request, return_id: str):
    """Émet un Coupon Avoir sécurisé à usage unique (AVOIR-XXXXXXXX) pour une demande de retour."""
    require_permission(request.auth, "orders.manage")
    ret_uid = parse_uuid(return_id, "Demande RMA introuvable.")
    r, created = await sync_to_async(_issue_return_coupon_sync, thread_sensitive=True)(ret_uid)
    if created:
        company_cfg = await sync_to_async(CompanySettings.get_solo)()
        validity_days = max(7, int(getattr(company_cfg, "coupon_validity_days", 90) or 90))
        await record_audit(
            request.auth,
            "RMA_COUPON_ISSUED",
            f"Coupon Avoir {r.issued_coupon_code} ({r.refund_amount_fcfa} FCFA) émis pour retour #{r.order.order_number}",
            "ReturnRequest",
            str(r.uid),
        )
        msg = (
            f"Votre retour pour « {r.item_label or r.order.order_number} » est validé. "
            f"Utilisez votre code avoir personnel {r.issued_coupon_code} ({r.refund_amount_fcfa:,} FCFA, valable {validity_days} jours) "
            f"lors de votre prochain achat ou demandez sa conversion en argent réel depuis votre espace Retours."
        ).replace(",", " ")
        if r.user_id:
            await create_notification(
                audience="CLIENT",
                recipient_id=r.user_id,
                category="ORDER",
                title=f"Coupon Avoir disponible : {r.issued_coupon_code}",
                message=msg,
                link="/returns",
            )
        r_subj, r_html = render_rma_email(
            r.order.order_number,
            r.order.full_name,
            r.request_type,
            r.status,
            msg,
        )
        fire_and_forget_email(to=r.order.email, subject=r_subj, html_body=r_html)
    return await _serialize_return_async(r)


@router.post("/v-ctrl-x9k/returns/{return_id}/mark-received", response=ReturnRequestOutSchema, auth=AsyncAdminAuthBearer())
async def admin_mark_return_received(
    request,
    return_id: str,
):
    """
    Coche l'article retourné comme physiquement récupéré dans nos locaux, remet optionnellement
    l'article en stock (restock_item=True par défaut) et déclenche AUTOMATIQUEMENT et de façon
    atomique l'émission du Coupon Avoir d'une valeur égale à l'article.
    """
    import json

    require_permission(request.auth, "orders.manage")
    ret_uid = parse_uuid(return_id, "Demande RMA introuvable.")
    actor_email = getattr(request.auth, "email", "") or "admin"
    should_restock = True
    should_notify_alerts = True
    if request.body:
        try:
            payload = json.loads(request.body.decode("utf-8"))
            if isinstance(payload, dict):
                if "restock_item" in payload:
                    should_restock = bool(payload["restock_item"])
                if "notify_alerts" in payload:
                    should_notify_alerts = bool(payload["notify_alerts"])
        except Exception:
            pass

    def _mark_received_and_issue_sync():
        restocked_qty = 0
        notified_alerts = 0
        with transaction.atomic():
            r = (
                ReturnRequest.objects.select_for_update()
                .select_related("order", "order_item", "order_item__variant", "order_item__product")
                .filter(uid=ret_uid)
                .first()
            )
            if not r:
                raise HttpError(404, "Demande RMA introuvable.")
            if r.status == ReturnRequest.StatusChoices.REJECTED:
                raise HttpError(400, "Impossible de réceptionner un retour refusé.")
            was_received = bool(r.item_received_in_premises)
            if not was_received:
                r.item_received_in_premises = True
                r.item_received_at = timezone.now()
                r.item_received_by = actor_email[:150]
                if r.status == ReturnRequest.StatusChoices.PENDING:
                    r.status = ReturnRequest.StatusChoices.APPROVED
                r.save(
                    update_fields=[
                        "item_received_in_premises",
                        "item_received_at",
                        "item_received_by",
                        "status",
                        "updated_at",
                    ]
                )
                # Réintégration automatique en stock (optionnelle, idempotente uniquement lors de la 1ère réception)
                if should_restock and r.order_item and r.order_item.variant_id:
                    v = ProductVariant.objects.select_for_update().select_related("product").filter(
                        id=r.order_item.variant_id
                    ).first()
                    if v:
                        prev_s = int(v.stock)
                        qty_add = max(1, int(r.quantity or 1))
                        v.stock = prev_s + qty_add
                        v.save(update_fields=["stock"])
                        restocked_qty = qty_add
                        if prev_s == 0 and v.stock > 0 and should_notify_alerts:
                            notified_alerts = _trigger_stock_alerts_sync(
                                v.product_id, v.product.name, v.product.slug, v.size, new_stock=v.stock
                            )
        # Émission automatique idempotente du coupon avoir dès réception physique en locaux
        r_after, coupon_created = _issue_return_coupon_sync(ret_uid)
        return r_after, (not was_received), coupon_created, restocked_qty, notified_alerts

    r, newly_received, coupon_created, restocked_qty, notified_alerts = await sync_to_async(
        _mark_received_and_issue_sync, thread_sensitive=True
    )()
    if newly_received or coupon_created:
        company_cfg = await sync_to_async(CompanySettings.get_solo)()
        validity_days = max(7, int(getattr(company_cfg, "coupon_validity_days", 90) or 90))
        cashout_days = max(1, int(getattr(company_cfg, "coupon_cashout_processing_days", 3) or 3))
        await record_audit(
            request.auth,
            "RMA_RECEIVED_AND_COUPON_ISSUED",
            f"Article réceptionné dans nos locaux pour #{r.order.order_number} ({r.item_label or 'commande'}) → "
            f"Coupon Avoir {r.issued_coupon_code} ({r.refund_amount_fcfa} FCFA) émis automatiquement"
            + (f" | Remis en stock (+{restocked_qty})" if restocked_qty else "")
            + (f" | {notified_alerts} alerte(s) stock notifiée(s)" if notified_alerts else ""),
            "ReturnRequest",
            str(r.uid),
        )
        msg = (
            f"Votre article retourné (« {r.item_label or r.order.order_number} ») a bien été récupéré dans nos locaux. "
            f"Votre Coupon Avoir personnel {r.issued_coupon_code} d'une valeur de {r.refund_amount_fcfa:,} FCFA "
            f"(valable {validity_days} jours) est actif dès maintenant. Vous pouvez l'utiliser sur un nouvel achat ou "
            f"demander son versement en argent réel (traitement sous {cashout_days} jours ouvrés) depuis votre espace Retours."
        ).replace(",", " ")
        if r.user_id:
            await create_notification(
                audience="CLIENT",
                recipient_id=r.user_id,
                category="ORDER",
                title=f"Colis reçu • Coupon Avoir {r.issued_coupon_code} émis",
                message=msg,
                link="/returns",
            )
        r_subj, r_html = render_rma_email(
            r.order.order_number,
            r.order.full_name,
            r.request_type,
            r.status,
            msg,
        )
        fire_and_forget_email(to=r.order.email, subject=r_subj, html_body=r_html)
    return await _serialize_return_async(r)


@router.post("/orders/my/returns/{return_id}/request-cashout", response=ReturnRequestOutSchema, auth=AsyncAuthBearer())
async def client_request_coupon_cashout(request, return_id: str, data: ReturnCashoutRequestSchema):
    """
    Permet au client de réclamer le montant de son Coupon Avoir en argent réel.
    Sécurité anti-double-dépense : verrouillage pessimiste sur ReturnRequest + PromoCode,
    vérification que le coupon n'a jamais été utilisé, et désactivation IMMÉDIATE du coupon.
    """
    ret_uid = parse_uuid(return_id, "Demande RMA introuvable.")
    user_id = request.auth.id

    def _request_cashout_atomic() -> ReturnRequest:
        with transaction.atomic():
            r = (
                ReturnRequest.objects.select_for_update()
                .select_related("order", "order_item")
                .filter(uid=ret_uid, user_id=user_id)
                .first()
            )
            if not r:
                raise HttpError(404, "Demande de retour introuvable dans votre espace client.")
            if not r.issued_coupon_code:
                raise HttpError(
                    400,
                    "Aucun coupon avoir n'a encore été émis pour ce retour. L'article doit d'abord être réceptionné dans nos locaux.",
                )
            if r.cashout_status in (
                ReturnRequest.CashoutStatusChoices.REQUESTED,
                ReturnRequest.CashoutStatusChoices.APPROVED,
                ReturnRequest.CashoutStatusChoices.TRANSFERRED,
            ):
                raise HttpError(400, "Une demande de retrait en argent réel est déjà en cours ou effectuée pour ce coupon.")

            promo = PromoCode.objects.select_for_update().filter(code=r.issued_coupon_code).first()
            if not promo:
                raise HttpError(400, "Le coupon avoir associé est introuvable.")
            if int(promo.uses_count or 0) > 0:
                raise HttpError(
                    400,
                    "Ce coupon avoir a déjà été utilisé sur une commande et ne peut plus être converti en argent réel.",
                )
            if not promo.is_active:
                raise HttpError(400, "Ce coupon avoir n'est plus actif et ne peut pas être converti.")
            if promo.expires_at and promo.expires_at < timezone.now():
                raise HttpError(400, "Ce coupon avoir a expiré.")

            # Anti-double-dépense : désactiver IMMÉDIATEMENT le coupon dès le dépôt de la demande de retrait
            promo.is_active = False
            promo.save(update_fields=["is_active"])

            r.cashout_status = ReturnRequest.CashoutStatusChoices.REQUESTED
            r.cashout_method = data.cashout_method.strip().upper()
            r.cashout_account_name = data.cashout_account_name.strip()
            r.cashout_account_details = data.cashout_account_details.strip()
            r.cashout_requested_at = timezone.now()
            r.cashout_admin_note = ""
            r.save(
                update_fields=[
                    "cashout_status",
                    "cashout_method",
                    "cashout_account_name",
                    "cashout_account_details",
                    "cashout_requested_at",
                    "cashout_admin_note",
                    "updated_at",
                ]
            )
            return r

    r = await sync_to_async(_request_cashout_atomic, thread_sensitive=True)()
    company_cfg = await sync_to_async(CompanySettings.get_solo)()
    cashout_days = max(1, int(getattr(company_cfg, "coupon_cashout_processing_days", 3) or 3))

    await create_notification(
        audience="ADMIN",
        required_permission="orders.manage",
        category="ORDER",
        title=f"Demande de retrait argent réel — {r.issued_coupon_code}",
        message=(
            f"{r.order.full_name} demande le transfert de {r.refund_amount_fcfa:,} FCFA "
            f"via {r.cashout_method} ({r.cashout_account_details}). Coupon {r.issued_coupon_code} gelé."
        ).replace(",", " "),
        link="/obsidian-atelier-x9k/returns",
    )
    await record_audit(
        request.auth,
        "RMA_CASHOUT_REQUESTED",
        f"Demande de retrait {r.refund_amount_fcfa} FCFA sur coupon {r.issued_coupon_code} "
        f"({r.cashout_method}: {r.cashout_account_details}). Coupon gelé anti-double-dépense.",
        "ReturnRequest",
        str(r.uid),
    )
    msg = (
        f"Votre demande de transfert en argent réel de {r.refund_amount_fcfa:,} FCFA "
        f"(via {r.cashout_method} — {r.cashout_account_details}) est enregistrée. "
        f"Votre coupon {r.issued_coupon_code} a été gelé par sécurité. "
        f"Délai estimé de traitement : {cashout_days} jours ouvrés."
    ).replace(",", " ")
    r_subj, r_html = render_rma_email(
        r.order.order_number,
        r.order.full_name,
        "RETRAIT ARGENT RÉEL",
        "REQUESTED",
        msg,
    )
    fire_and_forget_email(to=r.order.email, subject=r_subj, html_body=r_html)
    return await _serialize_return_async(r)


@router.patch("/v-ctrl-x9k/returns/{return_id}/cashout", response=ReturnRequestOutSchema, auth=AsyncAdminAuthBearer())
async def admin_process_coupon_cashout(request, return_id: str, data: AdminReturnCashoutPatchSchema):
    """
    Gère la demande de retrait en argent réel côté administration (APPROVED → TRANSFERRED ou REJECTED).
    Si REJECTED, réactive automatiquement le coupon avoir (si jamais utilisé) afin que le client ne perde rien.
    """
    require_permission(request.auth, "orders.manage")
    ret_uid = parse_uuid(return_id, "Demande RMA introuvable.")

    def _process_cashout_atomic() -> ReturnRequest:
        with transaction.atomic():
            r = (
                ReturnRequest.objects.select_for_update()
                .select_related("order", "order_item")
                .filter(uid=ret_uid)
                .first()
            )
            if not r:
                raise HttpError(404, "Demande RMA introuvable.")
            if r.cashout_status == ReturnRequest.CashoutStatusChoices.NONE:
                raise HttpError(400, "Aucune demande de retrait en argent réel n'a été soumise par le client.")
            if r.cashout_status == ReturnRequest.CashoutStatusChoices.TRANSFERRED:
                raise HttpError(400, "Ce transfert a déjà été marqué comme effectué.")

            next_status = data.cashout_status
            if next_status == ReturnRequest.CashoutStatusChoices.TRANSFERRED and not data.cashout_transfer_reference.strip():
                raise HttpError(400, "Veuillez saisir la référence de virement / transaction pour clôturer le transfert.")

            promo = (
                PromoCode.objects.select_for_update().filter(code=r.issued_coupon_code).first()
                if r.issued_coupon_code
                else None
            )

            r.cashout_status = next_status
            r.cashout_admin_note = data.cashout_admin_note.strip()
            if data.cashout_transfer_reference.strip():
                r.cashout_transfer_reference = data.cashout_transfer_reference.strip()

            if next_status == ReturnRequest.CashoutStatusChoices.TRANSFERRED:
                r.cashout_processed_at = timezone.now()
                r.status = ReturnRequest.StatusChoices.COMPLETED
                if promo and promo.is_active:
                    promo.is_active = False
                    promo.save(update_fields=["is_active"])
            elif next_status == ReturnRequest.CashoutStatusChoices.REJECTED:
                r.cashout_processed_at = timezone.now()
                # Réactiver automatiquement le coupon si jamais utilisé afin que le client conserve son avoir
                if promo and int(promo.uses_count or 0) == 0:
                    promo.is_active = True
                    promo.save(update_fields=["is_active"])

            r.save(
                update_fields=[
                    "cashout_status",
                    "cashout_transfer_reference",
                    "cashout_admin_note",
                    "cashout_processed_at",
                    "status",
                    "updated_at",
                ]
            )
            return r

    r = await sync_to_async(_process_cashout_atomic, thread_sensitive=True)()
    await record_audit(
        request.auth,
        f"RMA_CASHOUT_{r.cashout_status}",
        f"Retrait {r.refund_amount_fcfa} FCFA ({r.issued_coupon_code}) → {r.cashout_status}"
        + (f" | Réf: {r.cashout_transfer_reference}" if r.cashout_transfer_reference else "")
        + (f" | Note: {r.cashout_admin_note}" if r.cashout_admin_note else ""),
        "ReturnRequest",
        str(r.uid),
    )

    if r.cashout_status == ReturnRequest.CashoutStatusChoices.TRANSFERRED:
        msg = (
            f"Votre transfert de {r.refund_amount_fcfa:,} FCFA via {r.cashout_method} "
            f"({r.cashout_account_details}) a été effectué ! Référence : {r.cashout_transfer_reference}."
        ).replace(",", " ")
        title = f"Transfert effectué : {r.refund_amount_fcfa:,} FCFA".replace(",", " ")
    elif r.cashout_status == ReturnRequest.CashoutStatusChoices.APPROVED:
        msg = (
            f"Votre demande de retrait de {r.refund_amount_fcfa:,} FCFA ({r.cashout_method}) "
            f"est validée et en cours de virement."
        ).replace(",", " ")
        title = "Demande de retrait validée"
    else:
        msg = (
            f"Votre demande de retrait n'a pas pu aboutir ({r.cashout_admin_note or 'coordonnées à vérifier'}). "
            f"Votre Coupon Avoir {r.issued_coupon_code} a été réactivé automatiquement."
        )
        title = f"Retrait refusé • Coupon {r.issued_coupon_code} réactivé"

    if r.user_id:
        await create_notification(
            audience="CLIENT",
            recipient_id=r.user_id,
            category="ORDER",
            title=title,
            message=msg,
            link="/returns",
        )
    r_subj, r_html = render_rma_email(
        r.order.order_number,
        r.order.full_name,
        "RETRAIT ARGENT RÉEL",
        r.cashout_status,
        msg,
    )
    fire_and_forget_email(to=r.order.email, subject=r_subj, html_body=r_html)
    return await _serialize_return_async(r)


# --- ALERTES RETOUR EN STOCK ---
@router.post("/stock-alerts", response={201: dict})
async def create_stock_alert(request, data: StockAlertCreateSchema):
    prod_uid = parse_uuid(data.product_id, "Produit introuvable.")
    product = await Product.objects.filter(uid=prod_uid, is_active=True).only("id", "name").afirst()
    if not product:
        raise HttpError(404, "Produit introuvable.")
    clean_size = data.size.strip()
    clean_email = data.email.strip().lower()
    await StockAlert.objects.aget_or_create(
        product_id=product.id,
        size=clean_size,
        email=clean_email,
        notified=False,
        defaults={"phone": data.phone.strip()},
    )
    # Pas d'e-mail de confirmation à l'inscription : l'alerte sera envoyée uniquement lors du retour en stock réel
    return 201, {"ok": True, "message": "Vous serez prévenu par e-mail dès le retour en stock de cette pièce."}


# --- NEWSLETTER / CLUB PRIVÉ ---
@router.post("/newsletter/subscribe", response={201: dict})
async def subscribe_newsletter(request, data: NewsletterSubscribeSchema):
    email = data.email.strip().lower()
    sub, created = await NewsletterSubscriber.objects.aget_or_create(
        email=email,
        defaults={"source": data.source or "footer", "is_active": True},
    )
    if not created and not sub.is_active:
        sub.is_active = True
        await sub.asave(update_fields=["is_active"])
    if created:
        site_url = resolve_public_site_url(request)
        n_subj, n_html = render_newsletter_welcome_email(site_url)
        send_or_defer_email(to=email, subject=n_subj, html_body=n_html, category="NEWSLETTER")
    return 201, {
        "ok": True,
        "already_subscribed": not created,
        "message": "Bienvenue au Club Privé ETSLE — un e-mail de confirmation vient de vous être envoyé.",
    }


@router.get("/v-ctrl-x9k/newsletter", response=List[NewsletterOutSchema], auth=AsyncAdminAuthBearer())
async def admin_list_newsletter(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    require_permission(request.auth, "customers.view")
    start, end = _clamp_pagination(limit, offset)
    return [s async for s in NewsletterSubscriber.objects.filter().order_by("-created_at")[start:end]]


def _is_valid_image_bytes(content: bytes) -> bool:
    if len(content) < 12:
        return False
    # JPEG, PNG, GIF, WEBP (RIFF....WEBP), AVIF (....ftyp)
    if content[:3] == b"\xff\xd8\xff":
        return True
    if content[:8] == b"\x89PNG\r\n\x1a\n":
        return True
    if content[:6] in (b"GIF87a", b"GIF89a"):
        return True
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return True
    if content[4:8] == b"ftyp":
        return True
    return False


# --- MÉDIATHÈQUE CLOUDFLARE R2 (CRUD + OPTIMISATION WEBP + RBAC) ---
MEDIA_READ_PERMS = (
    "media.manage",
    "products.manage",
    "collections.manage",
    "looks.manage",
    "drops.manage",
    "cms.manage",
)


def _require_media_read(user) -> None:
    if not user or not any(user.has_estle_perm(p) for p in MEDIA_READ_PERMS):
        raise HttpError(403, "Permission requise : media.manage")


def _require_media_write(user) -> None:
    require_permission(user, "media.manage")


def _serialize_media(m: Media, usage_count: int = 0) -> dict:
    return {
        "id": str(m.uid),
        "nom_original": m.nom_original,
        "chemin_relatif": m.chemin_relatif,
        "url": m.public_url,
        "dossier": m.dossier,
        "taille_octets": m.taille_octets,
        "type_mime": m.type_mime,
        "usage_count": usage_count,
        "created_at": m.created_at,
    }


DEFAULT_MEDIA_FOLDERS = (
    "produits/vetements",
    "produits/footwear",
    "produits/accessoires",
    "collections",
    "looks",
    "editorial",
    "drops",
    "news",
    "general",
)


async def _list_media_folders_with_counts() -> List[dict]:
    def _query():
        counts = dict(
            Media.objects.values_list("dossier")
            .annotate(total=Count("id"))
            .values_list("dossier", "total")
        )
        folder_names = set(counts.keys())
        for name in MediaFolder.objects.values_list("nom", flat=True):
            folder_names.add(name)
        for default_name in DEFAULT_MEDIA_FOLDERS:
            folder_names.add(default_name)
        return [{"nom": name, "count": counts.get(name, 0)} for name in sorted(folder_names)]

    return await sync_to_async(_query)()


@router.get("/v-ctrl-x9k/media/status", response=MediaStatusOutSchema, auth=AsyncAdminAuthBearer())
async def admin_media_status(request):
    _require_media_read(request.auth)
    return get_r2_status()


@router.get("/v-ctrl-x9k/media/folders", response=List[MediaFolderOutSchema], auth=AsyncAdminAuthBearer())
async def admin_media_folders(request):
    _require_media_read(request.auth)
    return await _list_media_folders_with_counts()


@router.post("/v-ctrl-x9k/media/folders", response={201: MediaFolderOutSchema}, auth=AsyncAdminAuthBearer())
async def admin_create_media_folder(request, data: MediaFolderCreateSchema):
    _require_media_write(request.auth)
    clean_name = sanitize_folder(data.nom)
    await MediaFolder.objects.aget_or_create(nom=clean_name)
    count = await Media.objects.filter(dossier=clean_name).acount()
    await record_audit(
        request.auth,
        "MEDIA_FOLDER_CREATED",
        f"Dossier médiathèque créé : {clean_name}",
        "MediaFolder",
        clean_name,
    )
    return 201, {"nom": clean_name, "count": count}


@router.get("/v-ctrl-x9k/media", response=MediaListOutSchema, auth=AsyncAdminAuthBearer())
async def admin_list_media(
    request,
    dossier: Optional[str] = None,
    search: Optional[str] = None,
    page: int = 1,
    page_size: int = 40,
):
    """
    Liste les médias exclusivement depuis la table locale 'medias' (0 requête Classe A sur R2).
    """
    _require_media_read(request.auth)
    page = max(1, page)
    page_size = max(1, min(120, page_size))

    def _query():
        qs = Media.objects.annotate(usage_count=Count("product_images", distinct=True))
        if dossier and dossier.strip() and dossier.strip().upper() != "ALL":
            clean_d = sanitize_folder(dossier)
            qs = qs.filter(Q(dossier=clean_d) | Q(dossier__startswith=f"{clean_d}/"))
        if search and search.strip():
            q = search.strip()
            qs = qs.filter(
                Q(nom_original__icontains=q)
                | Q(chemin_relatif__icontains=q)
                | Q(dossier__icontains=q)
            )
        total = qs.count()
        offset = (page - 1) * page_size
        rows = list(qs.order_by("-created_at", "-id")[offset : offset + page_size])
        return total, rows

    total, rows = await sync_to_async(_query)()
    folders = await _list_media_folders_with_counts()
    return {
        "items": [_serialize_media(m, usage_count=getattr(m, "usage_count", 0)) for m in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
        "folders": folders,
        "r2_status": get_r2_status(),
    }


@router.post("/v-ctrl-x9k/media/upload", response={201: List[MediaOutSchema]}, auth=AsyncAdminAuthBearer())
async def admin_media_upload(
    request,
    files: List[UploadedFile] = File(...),
    dossier: str = Form("general"),
):
    _require_media_write(request.auth)
    if not files:
        raise HttpError(400, "Aucun fichier image fourni.")

    clean_folder = sanitize_folder(dossier)
    await MediaFolder.objects.aget_or_create(nom=clean_folder)

    created_items: List[dict] = []
    for f in files:
        raw_bytes = f.read()
        orig_name = Path(f.name or "image.webp").name
        try:
            uploaded = await sync_to_async(upload_webp_to_r2)(raw_bytes, orig_name, clean_folder)
        except ValueError as exc:
            raise HttpError(400, str(exc))
        except RuntimeError as exc:
            raise HttpError(503, str(exc))

        media_obj = await Media.objects.acreate(
            nom_original=orig_name,
            chemin_relatif=uploaded["chemin_relatif"],
            dossier=uploaded["dossier"],
            taille_octets=uploaded["taille_octets"],
            type_mime=uploaded["type_mime"],
        )
        created_items.append(_serialize_media(media_obj, usage_count=0))

    await record_audit(
        request.auth,
        "MEDIA_UPLOADED",
        f"{len(created_items)} image(s) WebP envoyée(s) dans '{clean_folder}'",
        "Media",
        created_items[0]["id"] if created_items else "",
    )
    return 201, created_items


@router.post("/v-ctrl-x9k/media/{media_id}/replace", response=MediaOutSchema, auth=AsyncAdminAuthBearer())
async def admin_media_replace(
    request,
    media_id: str,
    file: UploadedFile = File(...),
):
    """
    Remplace une image existante : uploade la nouvelle en WebP sur R2, met à jour la BDD,
    puis supprime l'ancien fichier sur Cloudflare R2.
    """
    _require_media_write(request.auth)
    m_uid = parse_uuid(media_id, "Média introuvable.")
    media_obj = await Media.objects.filter(uid=m_uid).afirst()
    if not media_obj:
        raise HttpError(404, "Média introuvable.")

    old_rel_path = media_obj.chemin_relatif
    raw_bytes = file.read()
    orig_name = Path(file.name or media_obj.nom_original).name

    try:
        uploaded = await sync_to_async(upload_webp_to_r2)(raw_bytes, orig_name, media_obj.dossier)
    except ValueError as exc:
        raise HttpError(400, str(exc))
    except RuntimeError as exc:
        raise HttpError(503, str(exc))

    media_obj.nom_original = orig_name
    media_obj.chemin_relatif = uploaded["chemin_relatif"]
    media_obj.taille_octets = uploaded["taille_octets"]
    media_obj.type_mime = uploaded["type_mime"]
    await media_obj.asave(
        update_fields=["nom_original", "chemin_relatif", "taille_octets", "type_mime"]
    )

    if old_rel_path and old_rel_path != media_obj.chemin_relatif:
        await sync_to_async(delete_from_r2)(old_rel_path)

    await record_audit(
        request.auth,
        "MEDIA_REPLACED",
        f"Image remplacée : {old_rel_path} -> {media_obj.chemin_relatif}",
        "Media",
        str(media_obj.uid),
    )
    usage_count = await ProductImage.objects.filter(media_id=media_obj.id).acount()
    return _serialize_media(media_obj, usage_count=usage_count)


@router.patch("/v-ctrl-x9k/media/{media_id}", response=MediaOutSchema, auth=AsyncAdminAuthBearer())
async def admin_media_update(request, media_id: str, data: MediaUpdateSchema):
    _require_media_write(request.auth)
    m_uid = parse_uuid(media_id, "Média introuvable.")
    media_obj = await Media.objects.filter(uid=m_uid).afirst()
    if not media_obj:
        raise HttpError(404, "Média introuvable.")

    clean_folder = sanitize_folder(data.dossier)
    await MediaFolder.objects.aget_or_create(nom=clean_folder)
    media_obj.dossier = clean_folder
    await media_obj.asave(update_fields=["dossier"])
    await record_audit(
        request.auth,
        "MEDIA_MOVED",
        f"Image déplacée vers le dossier '{clean_folder}' : {media_obj.chemin_relatif}",
        "Media",
        str(media_obj.uid),
    )
    usage_count = await ProductImage.objects.filter(media_id=media_obj.id).acount()
    return _serialize_media(media_obj, usage_count=usage_count)


@router.delete("/v-ctrl-x9k/media/{media_id}", response=dict, auth=AsyncAdminAuthBearer())
async def admin_media_delete(request, media_id: str):
    """
    Supprime l'image de la médiathèque (BDD) et supprime automatiquement l'objet sur Cloudflare R2.
    """
    _require_media_write(request.auth)
    m_uid = parse_uuid(media_id, "Média introuvable.")
    media_obj = await Media.objects.filter(uid=m_uid).afirst()
    if not media_obj:
        raise HttpError(404, "Média introuvable.")

    rel_path = media_obj.chemin_relatif
    await ProductImage.objects.filter(media_id=media_obj.id, image_url="").adelete()
    await media_obj.adelete()
    r2_deleted = await sync_to_async(delete_from_r2)(rel_path)
    await record_audit(
        request.auth,
        "MEDIA_DELETED",
        f"Image supprimée de la BDD et de R2 : {rel_path}",
        "Media",
        str(m_uid),
    )
    return {"deleted": True, "id": str(m_uid), "chemin_relatif": rel_path, "r2_deleted": r2_deleted}


# --- UPLOAD D'IMAGES RÉEL POUR L'ADMIN (COMPATIBLE R2 + WEBP + MÉDIATHÈQUE) ---
@router.post("/v-ctrl-x9k/upload-image", auth=AsyncAdminAuthBearer())
async def admin_upload_image(
    request,
    file: UploadedFile = File(...),
    dossier: str = Form("general"),
):
    _require_media_write(request.auth)
    content = file.read()
    orig_name = Path(file.name or "image.webp").name
    clean_folder = sanitize_folder(dossier)
    await MediaFolder.objects.aget_or_create(nom=clean_folder)

    try:
        uploaded = await sync_to_async(upload_webp_to_r2)(content, orig_name, clean_folder)
    except ValueError as exc:
        raise HttpError(400, str(exc))
    except RuntimeError as exc:
        raise HttpError(503, str(exc))

    media_obj = await Media.objects.acreate(
        nom_original=orig_name,
        chemin_relatif=uploaded["chemin_relatif"],
        dossier=uploaded["dossier"],
        taille_octets=uploaded["taille_octets"],
        type_mime=uploaded["type_mime"],
    )
    await record_audit(
        request.auth,
        "MEDIA_UPLOADED",
        f"Image importée : {media_obj.chemin_relatif}",
        "Media",
        str(media_obj.uid),
    )
    return {
        "id": str(media_obj.uid),
        "media_id": str(media_obj.uid),
        "url": media_obj.public_url,
        "chemin_relatif": media_obj.chemin_relatif,
        "dossier": media_obj.dossier,
        "filename": media_obj.nom_original,
        "taille_octets": media_obj.taille_octets,
        "type_mime": media_obj.type_mime,
    }


@router.post("/v-ctrl-x9k/upload-model", auth=AsyncAdminAuthBearer())
async def admin_upload_model(
    request,
    file: UploadedFile = File(...),
    previous_url: Optional[str] = None,
):
    if not request.auth or not (
        request.auth.has_estle_perm("cms.manage")
        or request.auth.has_estle_perm("collections.manage")
    ):
        raise HttpError(403, "Permission requise pour importer un modèle 3D.")

    content = file.read()
    try:
        uploaded = await sync_to_async(upload_glb_to_r2)(
            content,
            file.name or "figurine.glb",
            dossier="models/custom",
        )
    except ValueError as exc:
        raise HttpError(400, str(exc))
    except RuntimeError as exc:
        raise HttpError(503, str(exc))

    # Si un ancien modèle .glb personnalisé venait d'être uploadé (non encore utilisé ailleurs), le supprimer immédiatement de R2
    cleaned_prev = False
    if previous_url and previous_url.strip():
        cleaned_prev = await _cleanup_unused_custom_glb(previous_url.strip())

    await record_audit(
        request.auth,
        "HERO_GLB_UPLOADED_R2",
        "HeroModel3D",
        str(uploaded["chemin_relatif"]),
        f"Modèle 3D personnalisé importé sur R2 : {uploaded['filename']} ({uploaded['taille_octets']} o)",
    )
    return {
        "url": uploaded["url"],
        "filename": uploaded["filename"],
        "taille_octets": uploaded["taille_octets"],
        "storage_mode": uploaded["storage_mode"],
        "previous_deleted": cleaned_prev,
    }


# --- WEBHOOK PAIEMENT UNIQUE JÈKO (https://api.jeko.africa) ---
@router.post("/payments/webhook/jeko")
async def jeko_payment_webhook(request):
    import json as _json

    raw = request.body
    sig = (
        request.headers.get("Jeko-Signature")
        or request.headers.get("X-Jeko-Signature")
        or ""
    )
    if not verify_jeko_signature(raw, sig):
        raise HttpError(401, "Signature Jèko invalide.")

    try:
        payload = _json.loads(raw.decode("utf-8"))
    except Exception:
        raise HttpError(400, "Payload JSON invalide.")

    event_name = (
        request.headers.get("Jeko-Event")
        or payload.get("event")
        or payload.get("type")
        or ""
    ).lower()
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload

    order_number = str(
        data.get("reference")
        or payload.get("reference")
        or data.get("clientReference")
        or ""
    ).strip()
    status_val = str(
        data.get("status")
        or payload.get("status")
        or data.get("paymentStatus")
        or ""
    ).lower().strip()

    if order_number:
        is_success = status_val in ("success", "succeeded", "completed", "paid", "complete") or (
            event_name.endswith(".succeeded") or event_name.endswith(".completed")
        )
        is_failed = status_val in ("failed", "cancelled", "canceled", "expired", "rejected") or (
            event_name.endswith(".failed") or event_name.endswith(".cancelled")
        )
        raw_currency = str(data.get("currency") or payload.get("currency") or "").upper().strip()
        raw_amount_cents = data.get("amountCents")
        if raw_amount_cents is None:
            raw_amount_cents = payload.get("amountCents")

        def _apply_jeko_update():
            with transaction.atomic():
                order = (
                    Order.objects.select_for_update()
                    .filter(order_number=order_number)
                    .first()
                )
                if not order:
                    return None, None
                if order.payment_status == Order.PaymentStatusChoices.PAID:
                    return order, "ALREADY_PAID"
                if is_success:
                    if raw_currency != "XOF":
                        raise HttpError(400, "Devise Jèko XOF requise.")
                    if raw_amount_cents is None:
                        raise HttpError(400, "Montant Jèko (amountCents) requis.")
                    try:
                        paid_cents = int(raw_amount_cents)
                    except (ValueError, TypeError):
                        raise HttpError(400, "Montant Jèko invalide.")
                    if paid_cents < int(order.total_fcfa) * 100:
                        raise HttpError(400, "Montant Jèko inférieur au total de la commande.")
                    order.payment_status = Order.PaymentStatusChoices.PAID
                    if order.status == Order.StatusChoices.PENDING:
                        order.status = Order.StatusChoices.CONFIRMED
                    order.save(update_fields=["payment_status", "status"])
                    return order, "PAID"
                if is_failed and order.payment_status == Order.PaymentStatusChoices.PENDING:
                    order.payment_status = Order.PaymentStatusChoices.FAILED
                    order.save(update_fields=["payment_status"])
                    return order, "FAILED"
                return order, None

        updated_order, outcome = await sync_to_async(_apply_jeko_update, thread_sensitive=True)()
        if updated_order and outcome in ("PAID", "FAILED"):
            await record_audit(
                None,
                f"JEKO_WEBHOOK_{outcome}",
                f"Webhook Jèko {outcome} pour commande #{updated_order.order_number}",
                "Order",
                str(updated_order.uid),
            )

    return {"received": True}


# ============================================================================
# 8. COORDONNÉES ENTREPRISE CMS (TÉLÉPHONE, WHATSAPP FLOTTANT, ADRESSE, MAIL FORMULAIRES)
# ============================================================================

def _clean_whatsapp_digits(raw: str) -> str:
    digits = "".join(ch for ch in (raw or "") if ch.isdigit())
    return digits or "2250700000000"


@router.get("/company-settings", response=CompanySettingsOutSchema)
async def get_company_settings(request):
    return await sync_to_async(CompanySettings.get_solo)()


@router.get(
    "/v-ctrl-x9k/company-settings",
    response=CompanySettingsOutSchema,
    auth=AsyncAdminAuthBearer(),
)
async def admin_get_company_settings(request):
    require_permission(request.auth, "cms.manage")
    return await sync_to_async(CompanySettings.get_solo)()


@router.put(
    "/v-ctrl-x9k/company-settings",
    response=CompanySettingsOutSchema,
    auth=AsyncAdminAuthBearer(),
)
async def admin_update_company_settings(request, data: CompanySettingsWriteSchema):
    require_permission(request.auth, "cms.manage")

    def _save() -> CompanySettings:
        obj = CompanySettings.get_solo()
        obj.company_name = data.company_name.strip() or "ETSLE"
        obj.contact_email = data.contact_email.strip().lower()
        obj.form_recipient_email = ",".join(
            e.strip().lower()
            for e in data.form_recipient_email.split(",")
            if e.strip()
        ) or obj.contact_email
        obj.phone_display = data.phone_display.strip()
        obj.whatsapp_number = _clean_whatsapp_digits(data.whatsapp_number)
        obj.whatsapp_message = data.whatsapp_message.strip()
        obj.address = data.address.strip()
        obj.short_address = data.short_address.strip()
        obj.gps_coordinates = data.gps_coordinates.strip()
        obj.opening_hours = data.opening_hours.strip()
        obj.instagram_handle = data.instagram_handle.strip()
        obj.instagram_url = data.instagram_url.strip()
        obj.tiktok_handle = data.tiktok_handle.strip()
        obj.tiktok_url = data.tiktok_url.strip()
        obj.facebook_url = data.facebook_url.strip()
        obj.x_url = data.x_url.strip()
        obj.youtube_url = data.youtube_url.strip()
        obj.snapchat_url = data.snapchat_url.strip()
        obj.linkedin_url = data.linkedin_url.strip()
        obj.shipping_free_threshold_fcfa = max(0, int(data.shipping_free_threshold_fcfa))
        obj.shipping_abidjan_center_fcfa = max(0, int(data.shipping_abidjan_center_fcfa))
        obj.shipping_abidjan_periphery_fcfa = max(0, int(data.shipping_abidjan_periphery_fcfa))
        obj.shipping_interior_fcfa = max(0, int(data.shipping_interior_fcfa))
        obj.shipping_international_fcfa = max(0, int(data.shipping_international_fcfa))
        obj.shipping_international_free_threshold_fcfa = max(
            0, int(data.shipping_international_free_threshold_fcfa)
        )
        obj.shipping_periphery_communes = ",".join(
            c.strip().lower()
            for c in (data.shipping_periphery_communes or "").split(",")
            if c.strip()
        )
        obj.return_window_days = max(1, int(data.return_window_days))
        obj.return_coupon_delay_hours = max(1, int(data.return_coupon_delay_hours))
        obj.coupon_validity_days = max(7, int(data.coupon_validity_days))
        obj.coupon_cashout_processing_days = max(1, int(data.coupon_cashout_processing_days))
        obj.save()
        return obj

    updated = await sync_to_async(_save)()
    await record_audit(
        request.auth,
        "COMPANY_SETTINGS_UPDATED",
        f"Coordonnées entreprise mises à jour (WhatsApp: {updated.whatsapp_number}, Réception: {updated.form_recipient_email})",
        "CompanySettings",
        str(updated.uid),
    )
    return updated


# ============================================================================
# 9. GUIDE DES TAILLES DYNAMIQUE (SIZE GUIDE)
# ============================================================================

@router.get("/size-guide", response=List[SizeGuideOutSchema])
async def list_public_size_guide(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    start, end = _clamp_pagination(limit, offset)
    return [
        s
        async for s in SizeGuideEntry.objects.filter(is_active=True).order_by(
            "category", "display_order", "id"
        )[start:end]
    ]


@router.get(
    "/v-ctrl-x9k/size-guide",
    response=List[SizeGuideOutSchema],
    auth=AsyncAdminAuthBearer(),
)
async def admin_list_size_guide(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    require_permission(request.auth, "size_guide.manage")
    start, end = _clamp_pagination(limit, offset)
    return [
        s
        async for s in SizeGuideEntry.objects.filter().order_by(
            "category", "display_order", "id"
        )[start:end]
    ]


@router.post(
    "/v-ctrl-x9k/size-guide",
    response={201: SizeGuideOutSchema},
    auth=AsyncAdminAuthBearer(),
)
async def admin_create_size_guide(request, data: SizeGuideWriteSchema):
    require_permission(request.auth, "size_guide.manage")
    entry = await SizeGuideEntry.objects.acreate(
        category=data.category,
        size_label=data.size_label.strip(),
        chest_cm=data.chest_cm.strip(),
        length_cm=data.length_cm.strip(),
        shoulder_cm=data.shoulder_cm.strip(),
        waist_cm=data.waist_cm.strip(),
        hip_cm=data.hip_cm.strip(),
        inseam_cm=data.inseam_cm.strip(),
        eu_size=data.eu_size.strip(),
        us_size=data.us_size.strip(),
        foot_length_cm=data.foot_length_cm.strip(),
        fit_advice=data.fit_advice.strip(),
        display_order=data.display_order,
        is_active=data.is_active,
    )
    await record_audit(
        request.auth,
        "SIZE_GUIDE_CREATED",
        f"Entrée guide des tailles ajoutée : {entry.category} {entry.size_label}",
        "SizeGuideEntry",
        str(entry.uid),
    )
    return 201, entry


@router.put(
    "/v-ctrl-x9k/size-guide/{entry_id}",
    response=SizeGuideOutSchema,
    auth=AsyncAdminAuthBearer(),
)
async def admin_update_size_guide(request, entry_id: str, data: SizeGuideWriteSchema):
    require_permission(request.auth, "size_guide.manage")
    entry_uid = parse_uuid(entry_id, "Entrée guide des tailles introuvable.")
    entry = await SizeGuideEntry.objects.filter(uid=entry_uid).afirst()
    if not entry:
        raise HttpError(404, "Entrée guide des tailles introuvable.")
    entry.category = data.category
    entry.size_label = data.size_label.strip()
    entry.chest_cm = data.chest_cm.strip()
    entry.length_cm = data.length_cm.strip()
    entry.shoulder_cm = data.shoulder_cm.strip()
    entry.waist_cm = data.waist_cm.strip()
    entry.hip_cm = data.hip_cm.strip()
    entry.inseam_cm = data.inseam_cm.strip()
    entry.eu_size = data.eu_size.strip()
    entry.us_size = data.us_size.strip()
    entry.foot_length_cm = data.foot_length_cm.strip()
    entry.fit_advice = data.fit_advice.strip()
    entry.display_order = data.display_order
    entry.is_active = data.is_active
    await entry.asave()
    await record_audit(
        request.auth,
        "SIZE_GUIDE_UPDATED",
        f"Entrée guide des tailles modifiée : {entry.category} {entry.size_label}",
        "SizeGuideEntry",
        str(entry.uid),
    )
    return entry


@router.delete("/v-ctrl-x9k/size-guide/{entry_id}", auth=AsyncAdminAuthBearer())
async def admin_delete_size_guide(request, entry_id: str):
    require_permission(request.auth, "size_guide.manage")
    entry_uid = parse_uuid(entry_id, "Entrée guide des tailles introuvable.")
    deleted, _ = await SizeGuideEntry.objects.filter(uid=entry_uid).adelete()
    if not deleted:
        raise HttpError(404, "Entrée guide des tailles introuvable.")
    await record_audit(
        request.auth,
        "SIZE_GUIDE_DELETED",
        f"Entrée guide des tailles supprimée ({entry_uid})",
        "SizeGuideEntry",
        str(entry_uid),
    )
    return {"deleted": True, "id": str(entry_uid)}


# ============================================================================
# 10. CALENDRIER DES DROPS & ARCHIVES SOLD OUT
# ============================================================================

async def _serialize_drop_with_count(d: DropEvent) -> dict:
    sub_count = getattr(d, "sub_count", None)
    if sub_count is None:
        sub_count = await DropSubscriber.objects.filter(drop_id=d.id).acount()
    return {
        "id": str(d.uid),
        "title": d.title,
        "slug": d.slug,
        "code": d.code,
        "subtitle": d.subtitle,
        "description": d.description,
        "image_url": d.image_url,
        "release_date": d.release_date,
        "status": d.status,
        "limited_quantity": d.limited_quantity,
        "collection_slug": d.collection_slug,
        "is_featured": d.is_featured,
        "display_order": d.display_order,
        "is_active": d.is_active,
        "subscriber_count": sub_count,
        "created_at": d.created_at,
    }


@router.get("/drops", response=List[DropEventOutSchema])
async def list_public_drops(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    start, end = _clamp_pagination(limit, offset)
    qs = (
        DropEvent.objects.filter(is_active=True)
        .annotate(sub_count=Count("subscribers"))
        .order_by("-is_featured", "display_order", "-release_date", "-created_at")[start:end]
    )
    return [await _serialize_drop_with_count(d) async for d in qs]


@router.post("/drops/{drop_id}/subscribe", response={201: dict})
async def subscribe_to_drop(request, drop_id: str, data: DropSubscribeSchema):
    drop_uid = parse_uuid(drop_id, "Drop introuvable.")
    drop = await DropEvent.objects.filter(uid=drop_uid, is_active=True).afirst()
    if not drop:
        raise HttpError(404, "Drop introuvable.")
    email = data.email.strip().lower()
    sub, created = await DropSubscriber.objects.aget_or_create(
        drop_id=drop.id,
        email=email,
        defaults={"phone": data.phone.strip()},
    )
    if not created and data.phone.strip() and not sub.phone:
        sub.phone = data.phone.strip()
        await sub.asave(update_fields=["phone"])

    site_url = resolve_public_site_url(request)
    subj, html_body = render_drop_alert_email(drop.title, drop.code, site_url)
    send_or_defer_email(to=email, subject=subj, html_body=html_body, category="DROP")

    total = await DropSubscriber.objects.filter(drop_id=drop.id).acount()
    return 201, {
        "ok": True,
        "already_subscribed": not created,
        "subscriber_count": total,
        "message": f"Alerte VIP enregistrée pour {drop.code} — confirmation envoyée par e-mail.",
    }


@router.get(
    "/v-ctrl-x9k/drops",
    response=List[DropEventOutSchema],
    auth=AsyncAdminAuthBearer(),
)
async def admin_list_drops(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    require_permission(request.auth, "drops.manage")
    start, end = _clamp_pagination(limit, offset)
    qs = (
        DropEvent.objects.filter()
        .annotate(sub_count=Count("subscribers"))
        .order_by("-is_featured", "display_order", "-release_date", "-created_at")[start:end]
    )
    return [await _serialize_drop_with_count(d) async for d in qs]


@router.post(
    "/v-ctrl-x9k/drops",
    response={201: DropEventOutSchema},
    auth=AsyncAdminAuthBearer(),
)
async def admin_create_drop(request, data: DropEventWriteSchema):
    require_permission(request.auth, "drops.manage")
    base_slug = slugify(data.slug.strip() or data.title.strip()) or f"drop-{uuid.uuid4().hex[:6]}"
    unique_slug = base_slug
    idx = 2
    while await DropEvent.objects.filter(slug=unique_slug).aexists():
        unique_slug = f"{base_slug}-{idx}"
        idx += 1

    d = await DropEvent.objects.acreate(
        title=data.title.strip(),
        slug=unique_slug,
        code=data.code.strip() or "DROP",
        subtitle=data.subtitle.strip(),
        description=data.description.strip(),
        image_url=data.image_url.strip(),
        release_date=data.release_date,
        status=data.status,
        limited_quantity=data.limited_quantity,
        collection_slug=data.collection_slug.strip(),
        is_featured=data.is_featured,
        display_order=data.display_order,
        is_active=data.is_active,
    )
    await record_audit(
        request.auth,
        "DROP_CREATED",
        f"Drop créé : {d.code} — {d.title}",
        "DropEvent",
        str(d.uid),
    )
    return 201, await _serialize_drop_with_count(d)


@router.put(
    "/v-ctrl-x9k/drops/{drop_id}",
    response=DropEventOutSchema,
    auth=AsyncAdminAuthBearer(),
)
async def admin_update_drop(request, drop_id: str, data: DropEventWriteSchema):
    require_permission(request.auth, "drops.manage")
    drop_uid = parse_uuid(drop_id, "Drop introuvable.")
    d = await DropEvent.objects.filter(uid=drop_uid).afirst()
    if not d:
        raise HttpError(404, "Drop introuvable.")
    d.title = data.title.strip()
    if data.slug.strip():
        candidate = slugify(data.slug.strip())
        if candidate and not await DropEvent.objects.filter(slug=candidate).exclude(id=d.id).aexists():
            d.slug = candidate
    d.code = data.code.strip() or d.code
    d.subtitle = data.subtitle.strip()
    d.description = data.description.strip()
    d.image_url = data.image_url.strip()
    d.release_date = data.release_date
    d.status = data.status
    d.limited_quantity = data.limited_quantity
    d.collection_slug = data.collection_slug.strip()
    d.is_featured = data.is_featured
    d.display_order = data.display_order
    d.is_active = data.is_active
    await d.asave()
    await record_audit(
        request.auth,
        "DROP_UPDATED",
        f"Drop modifié : {d.code} — {d.title} ({d.status})",
        "DropEvent",
        str(d.uid),
    )
    return await _serialize_drop_with_count(d)


@router.delete("/v-ctrl-x9k/drops/{drop_id}", auth=AsyncAdminAuthBearer())
async def admin_delete_drop(request, drop_id: str):
    require_permission(request.auth, "drops.manage")
    drop_uid = parse_uuid(drop_id, "Drop introuvable.")
    deleted, _ = await DropEvent.objects.filter(uid=drop_uid).adelete()
    if not deleted:
        raise HttpError(404, "Drop introuvable.")
    await record_audit(
        request.auth,
        "DROP_DELETED",
        f"Drop supprimé ({drop_uid})",
        "DropEvent",
        str(drop_uid),
    )
    return {"deleted": True, "id": str(drop_uid)}


@router.get(
    "/v-ctrl-x9k/drops/{drop_id}/subscribers",
    response=List[DropSubscriberOutSchema],
    auth=AsyncAdminAuthBearer(),
)
async def admin_list_drop_subscribers(
    request, drop_id: str, limit: int = 200, offset: int = 0
):
    require_permission(request.auth, "drops.manage")
    drop_uid = parse_uuid(drop_id, "Drop introuvable.")
    d = await DropEvent.objects.filter(uid=drop_uid).afirst()
    if not d:
        raise HttpError(404, "Drop introuvable.")
    safe_limit = max(1, min(int(limit), 500))
    safe_offset = max(0, int(offset))
    return [
        s
        async for s in DropSubscriber.objects.filter(drop_id=d.id).order_by(
            "-created_at"
        )[safe_offset : safe_offset + safe_limit]
    ]


# ============================================================================
# 11. GALERIE 3D IMMERSIVE DU HERO — 10 SOCLES SYMÉTRIQUES PAR COLLECTION
# ============================================================================

HERO_TOTAL_SLOTS = 10


async def _cleanup_unused_custom_glb(old_url: str) -> bool:
    """
    Supprime obligatoirement un .glb personnalisé (R2 ou legacy local) dès qu'il n'est plus
    utilisé par aucune Collection ni HeroFigurine. Ne supprime JAMAIS les 10 .glb par défaut (/models/...).
    """
    clean = (old_url or "").strip()
    if not clean or is_protected_default_glb(clean):
        return False

    still_used_col = await Collection.objects.filter(hero_model_url=clean).aexists()
    if still_used_col:
        return False
    still_used_fig = await HeroFigurine.objects.filter(model_url=clean).aexists()
    if still_used_fig:
        return False

    return await sync_to_async(delete_custom_glb_url)(clean)


def _distribute_collections_over_10_slots(collections: List[Collection]) -> List[Collection]:
    """
    Répartit les collections actives sur exactement 10 socles symétriques (5 Gauche / 5 Droite) :
    - Si seules les 2 collections par défaut (streetwear & gothique) sont actives :
      les 5 socles de GAUCHE (indices pairs 0,2,4,6,8) = Streetwear,
      les 5 socles de DROITE (indices impairs 1,3,5,7,9) = Gothique.
    - Si d'autres collections sont ajoutées (N >= 3 ou autre combinaison) :
      partage égal (floor(10/N) + reste réparti par priorité) ET dispersion équilibrée
      en alternance Gauche/Droite tout au long du couloir (jamais regroupées dans un seul coin).
    """
    if not collections:
        return []

    by_slug = {c.slug.lower(): c for c in collections}
    ordered: List[Collection] = []
    for default_slug in ("streetwear", "gothique"):
        if default_slug in by_slug:
            ordered.append(by_slug[default_slug])
    for c in collections:
        if c.slug.lower() not in ("streetwear", "gothique"):
            ordered.append(c)

    # Cas par défaut exact : uniquement Streetwear + Gothique -> 5 Gauche / 5 Droite
    if len(ordered) == 2 and {c.slug.lower() for c in ordered} == {"streetwear", "gothique"}:
        sw = by_slug["streetwear"]
        go = by_slug["gothique"]
        slots: List[Collection] = []
        for idx in range(HERO_TOTAL_SLOTS):
            slots.append(sw if idx % 2 == 0 else go)
        return slots

    # Cas général (1, 2 custom, 3..10+ collections) : partage égal + dispersion gauche/droite
    selected = ordered[:HERO_TOTAL_SLOTS]
    k = len(selected)
    base = HERO_TOTAL_SLOTS // k
    rem = HERO_TOTAL_SLOTS % k
    remaining = [base + (1 if i < rem else 0) for i in range(k)]

    slots = []
    round_num = 0
    while len(slots) < HERO_TOTAL_SLOTS:
        # Pour k pair >= 4, décaler de +1 aux tours impairs afin que chaque collection apparaisse à gauche ET à droite
        order_indices = list(range(k))
        if k >= 4 and k % 2 == 0 and round_num % 2 == 1:
            order_indices = order_indices[1:] + order_indices[:1]

        progressed = False
        for i in order_indices:
            if remaining[i] > 0 and len(slots) < HERO_TOTAL_SLOTS:
                slots.append(selected[i])
                remaining[i] -= 1
                progressed = True
        if not progressed:
            break
        round_num += 1

    return slots


def _slot_to_hero_figurine(c: Collection, slot_idx: int) -> dict:
    side = "left" if slot_idx % 2 == 0 else "right"
    row_index = slot_idx // 2
    default_slot = DEFAULT_HERO_GLB_SLOTS[slot_idx % len(DEFAULT_HERO_GLB_SLOTS)]
    custom_url = (c.hero_model_url or "").strip()
    if custom_url and not is_protected_default_glb(custom_url):
        model_url = custom_url
        is_default_model = False
    elif custom_url and custom_url != DEFAULT_HERO_GLB_URL and custom_url.startswith("/models/"):
        model_url = custom_url
        is_default_model = True
    else:
        model_url = default_slot["url"]
        is_default_model = True

    is_starting = c.slug.lower() in {"streetwear", "gothique"}
    return {
        "id": f"slot-{slot_idx + 1}-{c.uid}",
        "key": f"{c.slug}-slot-{slot_idx + 1}",
        "source_type": "COLLECTION",
        "source_slug": c.slug,
        "collection_id": str(c.uid),
        "slot_index": slot_idx,
        "row_index": row_index,
        "side": side,
        "is_default_model": is_default_model,
        "badge": c.name.upper(),
        "title": c.name,
        "subtitle": c.subtitle or c.editorial_quote or f"Collection {c.name}",
        "description": c.description or f"Découvrez les silhouettes et pièces exclusives de la collection {c.name}.",
        "target_url": f"/collections/{c.slug}",
        "cta_label": "Entrer dans la collection" if is_starting else "Découvrir la collection",
        "model_url": model_url,
        "accent_color": c.accent_color or "#9A8253",
        "display_order": slot_idx + 1,
        "is_active": bool(c.is_active),
        "is_starting_universe": is_starting,
    }


@router.get("/hero-figurines", response=List[HeroFigurinePublicSchema])
async def list_public_hero_figurines(request):
    collections = [
        c
        async for c in Collection.objects.filter(is_active=True, show_in_hero=True).order_by(
            "showcase_index", "id"
        )
    ]
    if not collections:
        collections = [
            c
            async for c in Collection.objects.filter(is_active=True).order_by(
                "showcase_index", "id"
            )
        ]

    slot_collections = _distribute_collections_over_10_slots(collections)
    return [_slot_to_hero_figurine(col, idx) for idx, col in enumerate(slot_collections)]


@router.get("/v-ctrl-x9k/hero-models/defaults", auth=AsyncAdminAuthBearer())
async def admin_list_hero_default_models(request):
    if not request.auth or not (
        request.auth.has_estle_perm("cms.manage")
        or request.auth.has_estle_perm("collections.manage")
    ):
        raise HttpError(403, "Permission requise.")

    custom_models = []
    seen = set()
    async for col in Collection.objects.exclude(hero_model_url="").order_by("showcase_index", "id")[:100]:
        u = (col.hero_model_url or "").strip()
        if u and not is_protected_default_glb(u) and u not in seen:
            seen.add(u)
            custom_models.append(
                {
                    "url": u,
                    "filename": u.split("/")[-1],
                    "collection_name": col.name,
                    "collection_slug": col.slug,
                    "protected": False,
                }
            )

    return {
        "total_slots": HERO_TOTAL_SLOTS,
        "defaults": DEFAULT_HERO_GLB_SLOTS,
        "custom_models": custom_models,
    }


@router.get(
    "/v-ctrl-x9k/hero-figurines",
    response=List[HeroFigurineOutSchema],
    auth=AsyncAdminAuthBearer(),
)
async def admin_list_hero_figurines(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    require_permission(request.auth, "cms.manage")
    start, end = _clamp_pagination(limit, offset)
    return [f async for f in HeroFigurine.objects.filter().order_by("display_order", "id")[start:end]]


@router.post(
    "/v-ctrl-x9k/hero-figurines",
    response={201: HeroFigurineOutSchema},
    auth=AsyncAdminAuthBearer(),
)
async def admin_create_hero_figurine(request, data: HeroFigurineWriteSchema):
    require_permission(request.auth, "cms.manage")
    base_key = slugify(data.key.strip() or data.title.strip()) or f"univers-{uuid.uuid4().hex[:6]}"
    key = base_key
    if await HeroFigurine.objects.filter(key=key).aexists():
        key = f"{base_key}-{uuid.uuid4().hex[:4]}"

    fig = await HeroFigurine.objects.acreate(
        key=key,
        badge=data.badge.strip(),
        title=data.title.strip(),
        subtitle=data.subtitle.strip(),
        description=data.description.strip(),
        target_url=data.target_url.strip(),
        cta_label=data.cta_label.strip(),
        model_url=data.model_url.strip() or "/models/estle-samurai.glb",
        accent_color=data.accent_color.strip() or "#9A8253",
        display_order=data.display_order,
        is_active=data.is_active,
    )
    await record_audit(
        request.auth,
        "HERO_FIGURINE_CREATED",
        f"Figurine 3D Hero ajoutée : {fig.title} -> {fig.target_url}",
        "HeroFigurine",
        str(fig.uid),
    )
    return 201, fig


@router.put(
    "/v-ctrl-x9k/hero-figurines/{figurine_id}",
    response=HeroFigurineOutSchema,
    auth=AsyncAdminAuthBearer(),
)
async def admin_update_hero_figurine(request, figurine_id: str, data: HeroFigurineWriteSchema):
    require_permission(request.auth, "cms.manage")
    fig_uid = parse_uuid(figurine_id, "Figurine 3D introuvable.")
    fig = await HeroFigurine.objects.filter(uid=fig_uid).afirst()
    if not fig:
        raise HttpError(404, "Figurine 3D introuvable.")

    prev_model_url = (fig.model_url or "").strip()
    fig.badge = data.badge.strip()
    fig.title = data.title.strip()
    fig.subtitle = data.subtitle.strip()
    fig.description = data.description.strip()
    fig.target_url = data.target_url.strip()
    fig.cta_label = data.cta_label.strip()
    fig.model_url = data.model_url.strip() or DEFAULT_HERO_GLB_URL
    fig.accent_color = data.accent_color.strip() or "#9A8253"
    fig.display_order = data.display_order
    fig.is_active = data.is_active
    await fig.asave()
    if prev_model_url and prev_model_url != fig.model_url:
        await _cleanup_unused_custom_glb(prev_model_url)
    await record_audit(
        request.auth,
        "HERO_FIGURINE_UPDATED",
        f"Figurine 3D Hero modifiée : {fig.title} -> {fig.target_url}",
        "HeroFigurine",
        str(fig.uid),
    )
    return fig


@router.delete("/v-ctrl-x9k/hero-figurines/{figurine_id}", auth=AsyncAdminAuthBearer())
async def admin_delete_hero_figurine(request, figurine_id: str):
    require_permission(request.auth, "cms.manage")
    fig_uid = parse_uuid(figurine_id, "Figurine 3D introuvable.")
    fig = await HeroFigurine.objects.filter(uid=fig_uid).afirst()
    if not fig:
        raise HttpError(404, "Figurine 3D introuvable.")
    old_model_url = (fig.model_url or "").strip()
    await fig.adelete()
    if old_model_url:
        await _cleanup_unused_custom_glb(old_model_url)
    await record_audit(
        request.auth,
        "HERO_FIGURINE_DELETED",
        f"Figurine 3D Hero supprimée ({fig_uid})",
        "HeroFigurine",
        str(fig_uid),
    )
    return {"deleted": True, "id": str(fig_uid)}


# ============================================================================
# 12. CAMPAGNES ÉDITORIALES (LOOKBOOK MAGAZINE LUXE — PUBLIC & ADMIN)
# ============================================================================

VALID_SHOT_VARIANTS = {"FULL", "PORTRAIT", "LANDSCAPE", "DIPTYCH"}


def _serialize_editorial_campaign(c: EditorialCampaign) -> dict:
    shots_out = []
    shots = sorted(c.shots.all(), key=lambda s: (s.display_order, s.id))
    for s in shots:
        lk = s.look
        look_pieces = []
        if lk:
            pieces = sorted(lk.pieces.all(), key=lambda pc: (pc.order, pc.id))
            for pc in pieces:
                prod = pc.product
                img_url = ""
                if prod:
                    imgs = sorted(prod.images.all(), key=lambda im: (im.display_order, im.id))
                    if imgs and imgs[0].resolved_url:
                        img_url = imgs[0].resolved_url
                look_pieces.append(
                    {
                        "id": str(pc.uid),
                        "role": pc.role,
                        "name": prod.name if prod else (pc.fallback_name or "Pièce ETSLE"),
                        "price_fcfa": prod.price_fcfa if prod else pc.fallback_price_fcfa,
                        "product_slug": prod.slug if prod else None,
                        "image": img_url or pc.fallback_image or "",
                    }
                )
        shots_out.append(
            {
                "id": str(s.uid),
                "image_url": s.image_url,
                "layout_variant": s.layout_variant,
                "plate_code": s.plate_code,
                "title": s.title,
                "caption": s.caption,
                "display_order": s.display_order,
                "look_id": str(lk.uid) if lk else None,
                "look_code": lk.code if lk else None,
                "look_title": lk.title if lk else None,
                "look_collection_slug": lk.collection.slug if (lk and lk.collection) else None,
                "look_pieces": look_pieces,
            }
        )

    col = c.collection
    return {
        "id": str(c.uid),
        "collection_id": str(col.uid) if col else None,
        "collection_name": col.name if col else None,
        "collection_slug": col.slug if col else None,
        "code": c.code,
        "title": c.title,
        "slug": c.slug,
        "season": c.season,
        "subtitle": c.subtitle,
        "manifesto": c.manifesto,
        "editorial_quote": c.editorial_quote,
        "cover_image": c.cover_image,
        "video_url": c.video_url,
        "location": c.location,
        "photographer": c.photographer,
        "art_director": c.art_director,
        "stylist": c.stylist,
        "models_cast": c.models_cast,
        "accent_color": c.accent_color,
        "display_order": c.display_order,
        "is_featured": c.is_featured,
        "is_active": c.is_active,
        "created_at": c.created_at,
        "updated_at": c.updated_at,
        "shots": shots_out,
    }


def _editorial_campaigns_qs(only_active: bool = False):
    qs = EditorialCampaign.objects.select_related("collection").prefetch_related(
        "shots__look__collection",
        "shots__look__pieces__product__images__media",
    )
    if only_active:
        qs = qs.filter(is_active=True)
    return qs.order_by("-is_featured", "display_order", "-created_at")


def _require_editorial_perm(user) -> None:
    if not user or not (
        user.has_estle_perm("cms.manage")
        or user.has_estle_perm("looks.manage")
        or user.has_estle_perm("collections.manage")
    ):
        raise HttpError(403, "Permission requise pour gérer les campagnes éditoriales.")


@router.get("/editorial-campaigns", response=List[EditorialCampaignOutSchema])
async def list_public_editorial_campaigns(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    start, end = _clamp_pagination(limit, offset)

    @sync_to_async
    def _fetch():
        return [_serialize_editorial_campaign(c) for c in _editorial_campaigns_qs(only_active=True)[start:end]]

    return await _fetch()


@router.get(
    "/v-ctrl-x9k/editorial-campaigns",
    response=List[EditorialCampaignOutSchema],
    auth=AsyncAdminAuthBearer(),
)
async def admin_list_editorial_campaigns(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    _require_editorial_perm(request.auth)
    start, end = _clamp_pagination(limit, offset)

    @sync_to_async
    def _fetch():
        return [_serialize_editorial_campaign(c) for c in _editorial_campaigns_qs(only_active=False)[start:end]]

    return await _fetch()


@router.post(
    "/v-ctrl-x9k/editorial-campaigns",
    response={201: EditorialCampaignOutSchema},
    auth=AsyncAdminAuthBearer(),
)
async def admin_create_editorial_campaign(request, data: EditorialCampaignWriteSchema):
    _require_editorial_perm(request.auth)

    @sync_to_async
    def _create():
        with transaction.atomic():
            base_slug = slugify(data.slug.strip() or data.title.strip()) or f"campagne-{uuid.uuid4().hex[:6]}"
            slug = base_slug
            idx = 2
            while EditorialCampaign.objects.filter(slug=slug).exists():
                slug = f"{base_slug}-{idx}"
                idx += 1

            col_obj = get_optional_by_uid(Collection, data.collection_id)
            camp = EditorialCampaign.objects.create(
                collection=col_obj,
                code=data.code.strip() or "CAMPAGNE",
                title=data.title.strip(),
                slug=slug,
                season=data.season.strip(),
                subtitle=data.subtitle.strip(),
                manifesto=data.manifesto.strip(),
                editorial_quote=data.editorial_quote.strip(),
                cover_image=data.cover_image.strip(),
                video_url=data.video_url.strip(),
                location=data.location.strip(),
                photographer=data.photographer.strip(),
                art_director=data.art_director.strip(),
                stylist=data.stylist.strip(),
                models_cast=data.models_cast.strip(),
                accent_color=data.accent_color.strip() or "#9A8253",
                display_order=data.display_order,
                is_featured=data.is_featured,
                is_active=data.is_active,
            )
            for s_idx, s in enumerate(data.shots, start=1):
                variant = (s.layout_variant or "PORTRAIT").upper()
                if variant not in VALID_SHOT_VARIANTS:
                    variant = "PORTRAIT"
                lk_obj = get_optional_by_uid(Look, s.look_id)
                EditorialShot.objects.create(
                    campaign=camp,
                    image_url=s.image_url.strip(),
                    layout_variant=variant,
                    plate_code=s.plate_code.strip() or f"PLANCHE {s_idx:02d}",
                    title=s.title.strip(),
                    caption=s.caption.strip(),
                    look=lk_obj,
                    display_order=s.display_order or s_idx,
                )
            fresh = _editorial_campaigns_qs(only_active=False).get(id=camp.id)
            return _serialize_editorial_campaign(fresh), str(camp.uid), camp.title

    serialized, uid_str, title = await _create()
    await record_audit(
        request.auth,
        "EDITORIAL_CAMPAIGN_CREATED",
        "EditorialCampaign",
        uid_str,
        f"Campagne éditoriale créée : {title}",
    )
    return 201, serialized


@router.put(
    "/v-ctrl-x9k/editorial-campaigns/{campaign_id}",
    response=EditorialCampaignOutSchema,
    auth=AsyncAdminAuthBearer(),
)
async def admin_update_editorial_campaign(request, campaign_id: str, data: EditorialCampaignWriteSchema):
    _require_editorial_perm(request.auth)
    camp_uid = parse_uuid(campaign_id, "Campagne éditoriale introuvable.")

    @sync_to_async
    def _update():
        with transaction.atomic():
            camp = EditorialCampaign.objects.filter(uid=camp_uid).first()
            if not camp:
                raise HttpError(404, "Campagne éditoriale introuvable.")

            col_obj = get_optional_by_uid(Collection, data.collection_id)
            camp.collection = col_obj
            camp.code = data.code.strip() or camp.code
            camp.title = data.title.strip()
            if data.slug.strip():
                candidate = slugify(data.slug.strip())
                if candidate and not EditorialCampaign.objects.filter(slug=candidate).exclude(id=camp.id).exists():
                    camp.slug = candidate
            camp.season = data.season.strip()
            camp.subtitle = data.subtitle.strip()
            camp.manifesto = data.manifesto.strip()
            camp.editorial_quote = data.editorial_quote.strip()
            camp.cover_image = data.cover_image.strip()
            camp.video_url = data.video_url.strip()
            camp.location = data.location.strip()
            camp.photographer = data.photographer.strip()
            camp.art_director = data.art_director.strip()
            camp.stylist = data.stylist.strip()
            camp.models_cast = data.models_cast.strip()
            camp.accent_color = data.accent_color.strip() or "#9A8253"
            camp.display_order = data.display_order
            camp.is_featured = data.is_featured
            camp.is_active = data.is_active
            camp.save()

            EditorialShot.objects.filter(campaign_id=camp.id).delete()
            for s_idx, s in enumerate(data.shots, start=1):
                variant = (s.layout_variant or "PORTRAIT").upper()
                if variant not in VALID_SHOT_VARIANTS:
                    variant = "PORTRAIT"
                lk_obj = get_optional_by_uid(Look, s.look_id)
                EditorialShot.objects.create(
                    campaign=camp,
                    image_url=s.image_url.strip(),
                    layout_variant=variant,
                    plate_code=s.plate_code.strip() or f"PLANCHE {s_idx:02d}",
                    title=s.title.strip(),
                    caption=s.caption.strip(),
                    look=lk_obj,
                    display_order=s.display_order or s_idx,
                )
            fresh = _editorial_campaigns_qs(only_active=False).get(id=camp.id)
            return _serialize_editorial_campaign(fresh), camp.title

    serialized, title = await _update()
    await record_audit(
        request.auth,
        "EDITORIAL_CAMPAIGN_UPDATED",
        "EditorialCampaign",
        str(camp_uid),
        f"Campagne éditoriale mise à jour : {title}",
    )
    return serialized


@router.delete("/v-ctrl-x9k/editorial-campaigns/{campaign_id}", auth=AsyncAdminAuthBearer())
async def admin_delete_editorial_campaign(request, campaign_id: str):
    _require_editorial_perm(request.auth)
    camp_uid = parse_uuid(campaign_id, "Campagne éditoriale introuvable.")
    deleted, _ = await EditorialCampaign.objects.filter(uid=camp_uid).adelete()
    if not deleted:
        raise HttpError(404, "Campagne éditoriale introuvable.")
    await record_audit(
        request.auth,
        "EDITORIAL_CAMPAIGN_DELETED",
        "EditorialCampaign",
        str(camp_uid),
        f"Campagne éditoriale supprimée ({camp_uid})",
    )
    return {"deleted": True, "id": str(camp_uid)}


# ============================================================================
# 13. ALERTES RETOUR EN STOCK (ADMIN INVENTAIRE)
# ============================================================================

@router.get("/v-ctrl-x9k/stock-alerts", auth=AsyncAdminAuthBearer())
async def admin_list_stock_alerts(
    request,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    require_permission(request.auth, "products.manage")
    start, end = _clamp_pagination(limit, offset)

    @sync_to_async
    def _fetch():
        alerts = list(
            StockAlert.objects.select_related("product")
            .order_by("notified", "-created_at")[start:end]
        )
        prod_ids = {a.product_id for a in alerts}
        variant_rows = ProductVariant.objects.filter(product_id__in=prod_ids).values_list(
            "product_id", "size", "stock"
        )
        stock_by_prod_size: dict[tuple[int, str], int] = {}
        stock_by_prod_total: dict[int, int] = {}
        for pid, sz, st in variant_rows:
            sz_key = (sz or "").strip().lower()
            st_val = int(st or 0)
            stock_by_prod_size[(pid, sz_key)] = stock_by_prod_size.get((pid, sz_key), 0) + st_val
            stock_by_prod_total[pid] = stock_by_prod_total.get(pid, 0) + st_val

        out = []
        for a in alerts:
            req_sz = (a.size or "").strip().lower()
            if not req_sz or req_sz == "all":
                avail = stock_by_prod_total.get(a.product_id, 0)
            else:
                avail = stock_by_prod_size.get((a.product_id, req_sz), 0)
            out.append(
                {
                    "id": str(a.uid),
                    "product_id": str(a.product.uid),
                    "product_name": a.product.name,
                    "product_slug": a.product.slug,
                    "size": a.size or "ALL",
                    "email": a.email,
                    "phone": a.phone or "",
                    "notified": bool(a.notified),
                    "in_stock": bool(a.product.is_active and avail > 0),
                    "available_stock": avail,
                    "created_at": a.created_at.isoformat(),
                }
            )
        return out

    return await _fetch()


@router.post("/v-ctrl-x9k/stock-alerts/dispatch", auth=AsyncAdminAuthBearer())
async def admin_dispatch_stock_alerts_wave(request):
    """
    Envoie par vague contrôlée (FIFO) les alertes StockAlert en attente dont le produit/taille est
    actuellement en stock (stock > 0), afin de notifier 100 % de la liste d'attente sans dépasser
    le quota journalier Brevo.
    """
    import json

    require_permission(request.auth, "products.manage")
    batch_size = 30
    if request.body:
        try:
            payload = json.loads(request.body.decode("utf-8"))
            if isinstance(payload, dict) and "batch_size" in payload:
                batch_size = int(payload["batch_size"] or 0)
        except Exception:
            batch_size = 30

    effective_limit = 250 if batch_size <= 0 else min(max(1, batch_size), 250)

    def _dispatch_sync():
        with transaction.atomic():
            pending_all = list(
                StockAlert.objects.select_for_update()
                .select_related("product")
                .filter(notified=False, product__is_active=True)
                .order_by("created_at", "id")
            )
            if not pending_all:
                return [], 0, 0

            prod_ids = {a.product_id for a in pending_all}
            in_stock_rows = ProductVariant.objects.filter(
                product_id__in=prod_ids, stock__gt=0
            ).values_list("product_id", "size")

            in_stock_by_prod: dict[int, set[str]] = {}
            for pid, sz in in_stock_rows:
                in_stock_by_prod.setdefault(pid, set()).add((sz or "").strip().lower())

            eligible: list[StockAlert] = []
            skipped_oos = 0
            for a in pending_all:
                avail_sizes = in_stock_by_prod.get(a.product_id, set())
                req_size = (a.size or "").strip().lower()
                if not avail_sizes:
                    skipped_oos += 1
                    continue
                if not req_size or req_size == "all" or req_size in avail_sizes:
                    eligible.append(a)
                else:
                    skipped_oos += 1

            to_send = eligible[:effective_limit]
            total_eligible = len(eligible)
            return to_send, total_eligible, skipped_oos

    to_send, total_eligible, skipped_oos = await sync_to_async(
        _dispatch_sync, thread_sensitive=True
    )()

    site_url = resolve_public_site_url(request)
    sent_count = 0
    stopped_early = False
    last_error = ""
    for alert in to_send:
        product_url = f"{site_url}/product/{alert.product.slug}"
        size_label = (alert.size or "").strip()
        subject, html_body = render_back_in_stock_email(
            alert.product.name, product_url, size=size_label
        )
        delivery = await send_brevo_email(
            to=alert.email,
            subject=subject,
            html_body=html_body,
            queue_on_failure=False,
            category="STOCK_ALERT",
        )
        if delivery.get("delivered"):
            await StockAlert.objects.filter(id=alert.id).aupdate(notified=True)
            sent_count += 1
        else:
            stopped_early = True
            last_error = str(delivery.get("error") or "Envoi temporairement indisponible")
            break

    remaining_eligible = max(0, total_eligible - sent_count)
    if sent_count > 0:
        await record_audit(
            request.auth,
            "STOCK_ALERTS_WAVE_DISPATCHED",
            f"Vague alertes stock envoyée : {sent_count} client(s) notifié(s), "
            f"{remaining_eligible} éligible(s) restant(s), {skipped_oos} en rupture"
            + (" (arrêt anticipé sur limite SMTP)" if stopped_early else ""),
            "StockAlert",
            "WAVE",
        )

    return {
        "sent_count": sent_count,
        "remaining_eligible_count": remaining_eligible,
        "skipped_out_of_stock_count": skipped_oos,
        "stopped_early": stopped_early,
        "last_error": last_error,
    }


@router.patch("/v-ctrl-x9k/stock-alerts/{alert_id}/notify", auth=AsyncAdminAuthBearer())
async def admin_mark_stock_alert_notified(request, alert_id: str):
    require_permission(request.auth, "products.manage")
    alert_uid = parse_uuid(alert_id, "Alerte stock introuvable.")
    alert = await StockAlert.objects.select_related("product").filter(uid=alert_uid).afirst()
    if not alert:
        raise HttpError(404, "Alerte stock introuvable.")

    req_size = (alert.size or "").strip()
    qs_var = ProductVariant.objects.filter(product_id=alert.product_id, stock__gt=0)
    if req_size and req_size.upper() != "ALL":
        qs_var = qs_var.filter(size__iexact=req_size)
    has_stock = await qs_var.aexists()
    if not has_stock:
        raise HttpError(
            400,
            "Impossible d'envoyer la notification : cette pièce/taille est encore en rupture de stock.",
        )

    site_url = resolve_public_site_url(request)
    product_url = f"{site_url}/product/{alert.product.slug}"
    subject, html_body = render_back_in_stock_email(
        alert.product.name, product_url, size=req_size
    )
    delivery = await send_brevo_email(
        to=alert.email,
        subject=subject,
        html_body=html_body,
        queue_on_failure=False,
        category="STOCK_ALERT",
    )
    if not delivery.get("delivered"):
        raise HttpError(
            502,
            "L'e-mail n'a pas pu être envoyé pour le moment. L'alerte reste en attente afin de pouvoir être renvoyée plus tard.",
        )

    alert.notified = True
    await alert.asave(update_fields=["notified"])
    await record_audit(
        request.auth,
        "STOCK_ALERT_NOTIFIED",
        f"Alerte réassort envoyée par e-mail : {alert.email} ({alert.product.name})",
        "StockAlert",
        str(alert.uid),
    )
    return {"id": str(alert.uid), "notified": True, "email_sent": True}


# ============================================================================
# 14. FILE D'ATTENTE E-MAILS DIFFÉRÉS (ADMIN PARAMÈTRES)
# ============================================================================

@router.get("/v-ctrl-x9k/email-queue", auth=AsyncAdminAuthBearer())
async def admin_get_email_queue(request):
    require_permission(request.auth, "cms.manage")

    @sync_to_async
    def _fetch():
        cfg = CompanySettings.get_solo()
        pending_count = QueuedEmail.objects.filter(
            status=QueuedEmail.StatusChoices.PENDING
        ).count()
        sent_count = QueuedEmail.objects.filter(
            status=QueuedEmail.StatusChoices.SENT
        ).count()
        failed_count = QueuedEmail.objects.filter(
            status=QueuedEmail.StatusChoices.FAILED
        ).count()
        items = list(
            QueuedEmail.objects.order_by("status", "-created_at")[:50]
        )
        quota = get_daily_email_quota_status_sync()
        return {
            "defer_non_urgent_emails": bool(cfg.defer_non_urgent_emails),
            "pending_count": pending_count,
            "sent_count": sent_count,
            "failed_count": failed_count,
            "daily_quota": quota,
            "items": [
                {
                    "id": str(it.uid),
                    "to_emails": it.to_emails,
                    "subject": it.subject,
                    "category": it.category,
                    "status": it.status,
                    "attempts": it.attempts,
                    "last_error": it.last_error,
                    "sent_at": it.sent_at.isoformat() if it.sent_at else None,
                    "created_at": it.created_at.isoformat(),
                }
                for it in items
            ],
        }

    return await _fetch()


@router.patch("/v-ctrl-x9k/email-queue/settings", auth=AsyncAdminAuthBearer())
async def admin_update_email_queue_settings(request):
    import json

    require_permission(request.auth, "cms.manage")
    defer_flag = False
    if request.body:
        try:
            payload = json.loads(request.body.decode("utf-8"))
            if isinstance(payload, dict) and "defer_non_urgent_emails" in payload:
                defer_flag = bool(payload["defer_non_urgent_emails"])
        except Exception:
            pass

    @sync_to_async
    def _save():
        cfg = CompanySettings.get_solo()
        cfg.defer_non_urgent_emails = defer_flag
        cfg.save(update_fields=["defer_non_urgent_emails", "updated_at"])
        return cfg.defer_non_urgent_emails

    saved = await _save()
    await record_audit(
        request.auth,
        "EMAIL_QUEUE_SETTINGS_UPDATED",
        f"Mode envoi différé e-mails non urgents : {'ACTIVÉ' if saved else 'DÉSACTIVÉ'}",
        "CompanySettings",
        "SOLO",
    )
    return {"defer_non_urgent_emails": saved}


@router.post("/v-ctrl-x9k/email-queue/flush", auth=AsyncAdminAuthBearer())
async def admin_flush_email_queue(request):
    import json

    require_permission(request.auth, "cms.manage")
    batch_size = 50
    if request.body:
        try:
            payload = json.loads(request.body.decode("utf-8"))
            if isinstance(payload, dict) and "batch_size" in payload:
                batch_size = int(payload["batch_size"] or 0)
        except Exception:
            batch_size = 50

    res = await sync_to_async(flush_queued_emails_sync, thread_sensitive=False)(batch_size)
    if res.get("sent_count", 0) > 0:
        await record_audit(
            request.auth,
            "EMAIL_QUEUE_FLUSHED",
            f"File d'attente e-mails : {res['sent_count']} envoyé(s), {res['remaining_pending']} en attente",
            "QueuedEmail",
            "FLUSH",
        )
    return res


@router.delete("/v-ctrl-x9k/email-queue/sent", auth=AsyncAdminAuthBearer())
async def admin_purge_sent_email_queue(request):
    require_permission(request.auth, "cms.manage")
    deleted, _ = await QueuedEmail.objects.filter(
        status=QueuedEmail.StatusChoices.SENT
    ).adelete()
    return {"deleted": deleted}


@router.delete("/v-ctrl-x9k/stock-alerts/{alert_id}", auth=AsyncAdminAuthBearer())
async def admin_delete_stock_alert(request, alert_id: str):
    require_permission(request.auth, "products.manage")
    alert_uid = parse_uuid(alert_id, "Alerte stock introuvable.")
    deleted, _ = await StockAlert.objects.filter(uid=alert_uid).adelete()
    if not deleted:
        raise HttpError(404, "Alerte stock introuvable.")
    await record_audit(
        request.auth,
        "STOCK_ALERT_DELETED",
        "StockAlert",
        str(alert_uid),
        f"Alerte réassort supprimée ({alert_uid})",
    )
    return {"deleted": True, "id": str(alert_uid)}


# ============================================================================
# 14. FACTURES PDF OFFICIELLES & EXPORTS CSV ADMIN (COMMANDES / STOCKS / CLIENTS)
# ============================================================================

def _csv_safe(val) -> str:
    s = "" if val is None else str(val)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


@router.get("/orders/{order_number}/invoice")
async def download_order_invoice_pdf(request, order_number: str, email: Optional[str] = None):
    """
    Télécharge la facture PDF officielle ETSLE d'une commande.
    Accessible au propriétaire connecté (JWT), à un administrateur, ou au client invité
    fournissant l'adresse e-mail exacte associée à la commande (?email=...).
    """
    try:
        order = await Order.objects.aget(order_number=order_number)
    except Order.DoesNotExist:
        raise HttpError(404, "Commande introuvable.")

    authorized = False
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        payload = decode_token(auth_header[7:].strip())
        uid_claim = payload.get("user_id") or payload.get("sub") if payload else None
        if uid_claim:
            User = get_user_model()
            caller = await User.objects.filter(id=uid_claim, is_active=True).afirst()
            if caller and (
                caller.is_staff
                or caller.is_superuser
                or order.user_id == caller.id
                or caller.email.lower() == order.email.lower()
            ):
                authorized = True

    if not authorized and email and email.strip().lower() == order.email.lower():
        authorized = True

    if not authorized:
        raise HttpError(403, "Authentification requise pour télécharger cette facture.")

    serialized = await _serialize_order(order)
    company = await sync_to_async(CompanySettings.get_solo)()
    company_dict = {
        "company_name": company.company_name,
        "legal_name": f"{company.company_name} SARL",
        "tagline": "MAISON DE MODE — ABIDJAN",
        "short_address": company.short_address,
        "contact_email": company.contact_email,
        "phone_display": company.phone_display,
    }
    pdf_bytes = generate_order_invoice_pdf(
        order={
            **serialized,
            "address": order.address_details,
            "created_at": order.created_at.isoformat(),
        },
        items=[
            {
                "product_name": it["product_name"],
                "size": it["size"],
                "color_name": it["color_name"],
                "quantity": it["quantity"],
                "unit_price_fcfa": it["unit_price_fcfa"],
                "line_total_fcfa": it["subtotal_fcfa"],
            }
            for it in serialized["items"]
        ],
        company=company_dict,
    )
    safe_num = "".join(ch for ch in order.order_number if ch.isalnum() or ch in ("-", "_")) or "ETSLE"
    resp = HttpResponse(pdf_bytes, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="Facture-{safe_num}.pdf"'
    return resp


@router.get("/v-ctrl-x9k/export/orders.csv", auth=AsyncAdminAuthBearer())
async def admin_export_orders_csv(request, limit: int = Query(500, ge=1, le=2000)):
    if not (request.auth.has_estle_perm("orders.view") or request.auth.has_estle_perm("orders.manage")):
        raise HttpError(403, "Permission 'orders.view' requise.")

    @sync_to_async
    def _build_csv() -> str:
        buf = io.StringIO()
        buf.write("\ufeff")  # UTF-8 BOM pour Excel
        writer = csv.writer(buf, delimiter=";")
        writer.writerow([
            "Numéro", "Date", "Client", "E-mail", "Téléphone",
            "Zone", "Ville", "Commune", "Adresse",
            "Statut", "Paiement", "Méthode", "Transporteur", "N° Suivi",
            "Sous-total FCFA", "Remise FCFA", "Livraison FCFA", "Total FCFA",
        ])
        for o in Order.objects.filter().order_by("-created_at")[:limit]:
            writer.writerow([
                _csv_safe(o.order_number),
                o.created_at.strftime("%Y-%m-%d %H:%M"),
                _csv_safe(o.full_name),
                _csv_safe(o.email),
                _csv_safe(o.phone),
                _csv_safe(o.delivery_zone_type),
                _csv_safe(o.city),
                _csv_safe(o.commune),
                _csv_safe(o.address_details),
                _csv_safe(o.status),
                _csv_safe(o.payment_status),
                _csv_safe(o.payment_method),
                _csv_safe(o.carrier_name),
                _csv_safe(o.tracking_number),
                o.subtotal_fcfa,
                o.discount_fcfa,
                o.shipping_fee_fcfa,
                o.total_fcfa,
            ])
        return buf.getvalue()

    csv_data = await _build_csv()
    resp = HttpResponse(csv_data.encode("utf-8"), content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = 'attachment; filename="etsle-commandes.csv"'
    return resp


@router.get("/v-ctrl-x9k/export/inventory.csv", auth=AsyncAdminAuthBearer())
async def admin_export_inventory_csv(request, limit: int = Query(500, ge=1, le=2000)):
    require_permission(request.auth, "products.manage")

    @sync_to_async
    def _build_csv() -> str:
        buf = io.StringIO()
        buf.write("\ufeff")
        writer = csv.writer(buf, delimiter=";")
        writer.writerow([
            "SKU Produit", "Produit", "Collection", "Prix FCFA", "Prix Barré FCFA",
            "Actif", "Rupture Forcée", "SKU Variante", "Taille", "Couleur", "Stock",
        ])
        qs = (
            ProductVariant.objects.select_related("product", "product__collection")
            .order_by("product__name", "size")[:limit]
        )
        for v in qs:
            p = v.product
            writer.writerow([
                _csv_safe(p.sku),
                _csv_safe(p.name),
                _csv_safe(p.collection.name if p.collection else ""),
                p.price_fcfa,
                p.compare_at_price_fcfa or 0,
                "OUI" if p.is_active else "NON",
                "OUI" if p.is_out_of_stock_override else "NON",
                _csv_safe(v.sku_variant),
                _csv_safe(v.size),
                _csv_safe(v.color_name),
                v.stock,
            ])
        return buf.getvalue()

    csv_data = await _build_csv()
    resp = HttpResponse(csv_data.encode("utf-8"), content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = 'attachment; filename="etsle-inventaire.csv"'
    return resp


@router.get("/v-ctrl-x9k/export/customers.csv", auth=AsyncAdminAuthBearer())
async def admin_export_customers_csv(request, limit: int = Query(500, ge=1, le=2000)):
    require_permission(request.auth, "customers.view")

    @sync_to_async
    def _build_csv() -> str:
        User = get_user_model()
        buf = io.StringIO()
        buf.write("\ufeff")
        writer = csv.writer(buf, delimiter=";")
        writer.writerow([
            "E-mail", "Prénom", "Nom", "Téléphone", "Ville", "Commune",
            "Type Compte", "Actif", "Date Inscription",
        ])
        for u in User.objects.filter(is_staff=False, is_superuser=False).order_by("-date_joined")[:limit]:
            writer.writerow([
                _csv_safe(u.email),
                _csv_safe(getattr(u, "first_name", "")),
                _csv_safe(getattr(u, "last_name", "")),
                _csv_safe(getattr(u, "phone_number", "")),
                _csv_safe(getattr(u, "default_city", "")),
                _csv_safe(getattr(u, "default_commune", "")),
                _csv_safe(getattr(u, "account_type", "CLIENT")),
                "OUI" if u.is_active else "NON",
                u.date_joined.strftime("%Y-%m-%d %H:%M") if getattr(u, "date_joined", None) else "",
            ])
        return buf.getvalue()

    csv_data = await _build_csv()
    resp = HttpResponse(csv_data.encode("utf-8"), content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = 'attachment; filename="etsle-clients.csv"'
    return resp









