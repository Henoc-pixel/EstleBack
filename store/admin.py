from django.contrib import admin
from .models import (
    Collection,
    Media,
    MediaFolder,
    Order,
    OrderItem,
    PaymentMethodConfig,
    Product,
    ProductImage,
    ProductSubCategory,
    ProductVariant,
    SiteContent,
    Look,
    LookPiece,
)


class ProductImageInline(admin.TabularInline):
    model = ProductImage
    extra = 1


class ProductVariantInline(admin.TabularInline):
    model = ProductVariant
    extra = 1


@admin.register(MediaFolder)
class MediaFolderAdmin(admin.ModelAdmin):
    list_display = ("nom", "created_at")
    search_fields = ("nom",)


@admin.register(Media)
class MediaAdmin(admin.ModelAdmin):
    list_display = ("nom_original", "dossier", "chemin_relatif", "taille_octets", "type_mime", "created_at")
    list_filter = ("dossier", "type_mime")
    search_fields = ("nom_original", "chemin_relatif", "dossier")
    readonly_fields = ("uid", "created_at")


@admin.register(Collection)
class CollectionAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "slug", "showcase_index", "is_featured")
    prepopulated_fields = {"slug": ("name",)}


@admin.register(ProductSubCategory)
class ProductSubCategoryAdmin(admin.ModelAdmin):
    list_display = ("universe", "name", "slug", "display_order", "is_active")
    list_filter = ("universe", "is_active")
    search_fields = ("name", "slug")
    prepopulated_fields = {"slug": ("name",)}


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "sku",
        "category",
        "collection",
        "price_fcfa",
        "is_new_arrival",
        "is_out_of_stock_override",
        "is_active",
    )
    list_filter = ("category", "collection", "is_new_arrival", "is_out_of_stock_override", "is_active")
    search_fields = ("name", "sku", "description")
    prepopulated_fields = {"slug": ("name",)}
    inlines = [ProductImageInline, ProductVariantInline]


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("order_number", "full_name", "phone", "city", "commune", "payment_method", "status", "total_fcfa", "created_at")
    list_filter = ("status", "payment_method", "delivery_zone_type", "city")
    search_fields = ("order_number", "full_name", "email", "phone")
    inlines = [OrderItemInline]


@admin.register(PaymentMethodConfig)
class PaymentMethodConfigAdmin(admin.ModelAdmin):
    list_display = ("name", "code", "is_active", "badge_label", "display_order")
    list_editable = ("is_active", "badge_label", "display_order")


@admin.register(SiteContent)
class SiteContentAdmin(admin.ModelAdmin):
    list_display = ("key", "title", "subtitle", "updated_at")


class LookPieceInline(admin.TabularInline):
    model = LookPiece
    extra = 3
    fields = ("order", "role", "product", "fallback_name", "fallback_price_fcfa", "fallback_image")
    autocomplete_fields = ["product"]


@admin.register(Look)
class LookAdmin(admin.ModelAdmin):
    list_display = ("code", "title", "season", "display_order", "is_active", "get_pieces_count", "created_at")
    list_editable = ("display_order", "is_active")
    list_filter = ("is_active", "season")
    search_fields = ("code", "title", "season", "styling_notes", "coordinates")
    inlines = [LookPieceInline]

    @admin.display(description="Pièces associées")
    def get_pieces_count(self, obj):
        return obj.pieces.count()


@admin.register(LookPiece)
class LookPieceAdmin(admin.ModelAdmin):
    list_display = ("look", "role", "product", "fallback_name", "fallback_price_fcfa", "order")
    list_filter = ("role", "look")
    search_fields = ("look__code", "look__title", "product__name", "fallback_name")
    autocomplete_fields = ["product", "look"]

