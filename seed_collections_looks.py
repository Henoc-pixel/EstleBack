import os
import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.settings")
django.setup()

from store.models import Collection, Look


def run():
    # Décaler les anciennes collections vers showcase_index >= 3 et theme LIGHT par défaut
    for idx, c in enumerate(
        Collection.objects.exclude(slug__in=["streetwear", "gothique"]).order_by("showcase_index", "id"),
        start=3,
    ):
        c.showcase_index = idx
        if not c.theme_preset:
            c.theme_preset = Collection.ThemePresetChoices.LIGHT
        c.save(update_fields=["showcase_index", "theme_preset"])

    # 1. Collection par défaut : STREETWEAR
    streetwear, _ = Collection.objects.update_or_create(
        slug="streetwear",
        defaults={
            "code": "01 — STREETWEAR",
            "name": "STREETWEAR",
            "subtitle": "Base Neutre, Contraste Urbain & Énergie Terreuse",
            "description": (
                "La collection STREETWEAR ESTLE joue le contraste net entre une base neutre "
                "(noir profond, blanc cassé, gris minéral, beige sable) et des accents vifs ou terreux "
                "(terracotta, vert olive, ambre). Volumes oversize 500GSM, coupes techniques et silhouettes "
                "pensées pour la rue contemporaine d'Abidjan."
            ),
            "editorial_quote": "« Contraste brut, neutralité précise, impact immédiat. »",
            "hero_image": "https://images.unsplash.com/photo-1523398002811-999ca8dec234?w=1600&auto=format&fit=crop&q=85",
            "secondary_image": "https://images.unsplash.com/photo-1515886657613-9f3515b0c78f?w=1400&auto=format&fit=crop&q=85",
            "theme_preset": Collection.ThemePresetChoices.STREETWEAR,
            "accent_color": "#D95D39",
            "showcase_index": 1,
            "shader_type": "kinetic",
            "is_featured": True,
            "is_active": True,
        },
    )

    # 2. Collection par défaut : GOTHIQUE
    gothique, _ = Collection.objects.update_or_create(
        slug="gothique",
        defaults={
            "code": "02 — GOTHIQUE",
            "name": "GOTHIQUE",
            "subtitle": "Noir Obsidienne, Architecture Nocturne & Éclat Minéral",
            "description": (
                "La collection GOTHIQUE ESTLE explore l'intensité du noir absolu et des teintes sombres "
                "(anthracite, charbon, vert sapin nocturne) sculptés par des éclats or antique et argent. "
                "Draperies cathédrales, trenchs monolithiques et accessoires métalliques éclairés comme en studio."
            ),
            "editorial_quote": "« L'ombre sculptée par la lumière — We are not here to fit in. »",
            "hero_image": "https://images.unsplash.com/photo-1509631179647-0177331693ae?w=1600&auto=format&fit=crop&q=85",
            "secondary_image": "https://images.unsplash.com/photo-1539109136881-3be0616acf4b?w=1400&auto=format&fit=crop&q=85",
            "theme_preset": Collection.ThemePresetChoices.GOTHIC,
            "accent_color": "#9A8253",
            "showcase_index": 2,
            "shader_type": "monolith",
            "is_featured": True,
            "is_active": True,
        },
    )

    # Affecter intelligemment les looks existants aux deux collections par défaut
    # Streetwear : looks urbains / puffer / varsity / sherpa / cyber
    streetwear_codes = {"LOOK 02", "LOOK 03", "LOOK 04", "LOOK 07", "LOOK 09", "LOOK 10", "LOOK 11"}
    # Gothique : looks sombres / obsidian / matrix / gothic trench
    gothique_codes = {"LOOK 01", "LOOK 05", "LOOK 06", "LOOK 08", "LOOK 12", "LOOK 13", "LOOK 14"}

    sw_count = Look.objects.filter(code__in=streetwear_codes).update(collection=streetwear)
    gt_count = Look.objects.filter(code__in=gothique_codes).update(collection=gothique)

    print(
        f"OK: STREETWEAR (id={streetwear.id}, looks={sw_count}), "
        f"GOTHIQUE (id={gothique.id}, looks={gt_count})"
    )


if __name__ == "__main__":
    run()
