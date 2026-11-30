import os
import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.settings")
django.setup()

from django.db import transaction
from store.models import Collection, Look, LookPiece


def run():
    # Récupérer les 7 silhouettes originales de la page Try The Look (LOOK 01 à LOOK 07)
    base_codes = [f"LOOK 0{i}" for i in range(1, 8)]
    base_looks = list(
        Look.objects.filter(code__in=base_codes)
        .prefetch_related("pieces")
        .order_by("display_order", "id")
    )
    # Garder une seule instance de chaque code LOOK 01..07
    unique_templates = []
    seen = set()
    for lk in base_looks:
        if lk.code not in seen:
            seen.add(lk.code)
            unique_templates.append(lk)

    if not unique_templates:
        raise RuntimeError("Aucun look de base LOOK 01..07 trouvé en base.")

    # Toutes les autres collections SAUF streetwear et gothique (intouchées)
    other_collections = list(
        Collection.objects.exclude(slug__in=["streetwear", "gothique"]).order_by("showcase_index", "id")
    )

    with transaction.atomic():
        for col in other_collections:
            # Retirer les anciens looks éventuels de cette collection
            col.looks.all().delete()

            # Copier les mêmes 7 silhouettes Try The Look vers cette collection
            for idx, tmpl in enumerate(unique_templates):
                new_look = Look.objects.create(
                    collection=col,
                    code=tmpl.code,
                    title=tmpl.title,
                    season=f"{col.name} • ABIDJAN STUDIO",
                    silhouette_image=tmpl.silhouette_image,
                    styling_notes=tmpl.styling_notes,
                    coordinates=tmpl.coordinates,
                    display_order=idx,
                    is_active=True,
                )
                for p in tmpl.pieces.all().order_by("order", "id"):
                    LookPiece.objects.create(
                        look=new_look,
                        role=p.role,
                        product=p.product,
                        fallback_name=p.fallback_name,
                        fallback_price_fcfa=p.fallback_price_fcfa,
                        fallback_image=p.fallback_image,
                        order=p.order,
                    )
            print(f"OK {col.slug}: {col.looks.count()} looks Try The Look copiés.")

    # Vérification que streetwear et gothique sont intacts
    for protected_slug in ("streetwear", "gothique"):
        c = Collection.objects.get(slug=protected_slug)
        print(f"INTACT {c.slug}: {c.looks.count()} looks")


if __name__ == "__main__":
    run()
